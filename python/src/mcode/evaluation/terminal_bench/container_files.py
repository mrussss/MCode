"""Container-side helpers using perl-base, Bash and GNU coreutils."""

COMMON = r"""
use strict;
use warnings;
use Fcntl qw(O_RDONLY O_WRONLY O_CREAT O_EXCL O_NOFOLLOW O_NONBLOCK O_APPEND :mode);
use File::Basename qw(dirname basename);
use File::Path qw(make_path);
binmode STDOUT, ':raw';
my $FILE_BYTES = 1048576;
my $TEXT_BYTES = 45056;
sub stat_path {
    my ($path) = @_;
    my @info = lstat($path);
    die "Cannot stat target: $!\n" if !@info && !$!{ENOENT};
    die "Expected a regular file\n" if @info && !S_ISREG($info[2]);
    return @info;
}
sub open_text {
    my ($path) = @_;
    my @before = stat_path($path);
    die "File does not exist\n" unless @before;
    sysopen(my $file, $path, O_RDONLY | O_NOFOLLOW | O_NONBLOCK) or die "Cannot open file: $!\n";
    my @opened = stat($file);
    die "File changed while opening\n" unless $before[0] == $opened[0] && $before[1] == $opened[1] && S_ISREG($opened[2]);
    return ($file, @before);
}
sub identity {
    my ($path) = @_;
    open(my $stat, '-|', 'stat', '--printf=%d:%i:%f:%s:%y:%z', '--', $path)
        or die "Cannot start stat: $!\n";
    my $value = <$stat>;
    close($stat) or die "Cannot stat target\n";
    return $value;
}
sub snapshot {
    my ($path) = @_;
    my $before = identity($path);
    my ($file, @info) = open_text($path);
    my $data = '';
    while (length($data) <= $FILE_BYTES) {
        my $n = read($file, my $chunk, $FILE_BYTES + 1 - length($data));
        die "Read error: $!\n" unless defined $n;
        last unless $n;
        $data .= $chunk;
    }
    die "File exceeds 1 MiB\n" if length($data) > $FILE_BYTES;
    die "File changed while reading\n" unless $before eq identity($path);
    return ($before, $data);
}
"""

READ = r"""
my ($path, $offset, $limit) = @ARGV;
my ($file) = open_text($path);
my ($remaining, $line, $count, $state, $page, $scanned) = (16777216 + $TEXT_BYTES, 1, 0, 'end', '', 0);
while ($remaining && $state ne 'done') {
    my $n = read($file, my $chunk, $remaining < 8192 ? $remaining : 8192);
    die "Read error: $!\n" unless defined $n;
    last unless $n;
    $remaining -= $n;
    for my $part ($chunk =~ /[^\n]*\n|[^\n]+/g) {
        if ($line < $offset) {
            $scanned += length($part);
            die "Requested offset exceeds the scan limit\n" if $scanned > 16777216;
            die "Expected text; found binary data\n" if index($part, "\0") >= 0;
            $line++ if substr($part, -1) eq "\n";
            next;
        }
        if ($count == $limit || (length($page) == $TEXT_BYTES && substr($page, -1) eq "\n")) {
            $state = 'done'; last;
        }
        my $room = $TEXT_BYTES - length($page);
        if (length($part) > $room) {
            $page .= substr($part, 0, $room);
            $state = 'partial';
            last;
        }
        $page .= $part;
        ++$count if substr($part, -1) eq "\n";
    }
    last if $state eq 'partial';
}
die "Requested offset exceeds the scan limit\n" if !$remaining && $line < $offset;
die "Line offset is beyond the end of the file\n" if $offset > 1 && !length($page);
die "Expected text; found binary data\n" if index($page, "\0") >= 0;
++$count if length($page) && substr($page, -1) ne "\n";
print "$count ", ($state eq 'done' ? 'more' : $state), "\n", $page;
"""

SNAPSHOT = r"""
my ($signature, $data) = snapshot($ARGV[0]);
print $signature, "\n", $data;
"""

STAGE = r"""
my ($path) = @ARGV;
make_path(dirname($path));
sysopen(my $file, $path, O_WRONLY | O_CREAT | O_EXCL, 0600) or die "Cannot stage file: $!\n";
close($file) or die "Cannot close staged file: $!\n";
"""

APPEND = r"""
my ($path) = @ARGV;
sysopen(my $file, $path, O_WRONLY | O_APPEND | O_NOFOLLOW | O_NONBLOCK) or die "Cannot open stage: $!\n";
while (1) {
    my $count = read(STDIN, my $chunk, 8192);
    die "Cannot read write payload: $!\n" unless defined $count;
    last unless $count;
    print {$file} $chunk or die "Cannot write stage: $!\n";
}
close($file) or die "Cannot close stage: $!\n";
"""

INSTALL = r"""
my ($stage, $path, $expected) = @ARGV;
my @info = stat_path($path);
chmod(@info ? ($info[2] & 0777) : 0644, $stage) or die "Cannot set file mode: $!\n";
if (length($expected)) {
    die "File changed during edit\n" unless identity($path) eq $expected;
}
rename($stage, $path) or die "Atomic rename failed: $!\n";
"""

CLEANUP = r"""
unlink($ARGV[0]) or die "Cannot remove stage: $!\n" unless !-e $ARGV[0];
"""

LIST = r"""
my ($path, $limit) = @ARGV;
opendir(my $dir, $path) or die "Cannot list directory: $!\n";
my @names = sort grep { $_ ne '.' && $_ ne '..' } readdir($dir);
my $written = 0;
for my $name (@names) {
    last if !$limit--;
    my $full = "$path/$name";
    my $type = -l $full ? 'symlink' : -d _ ? 'directory' : -f _ ? 'file' : 'special';
    $name =~ s/([\x00-\x1f\x7f])/sprintf('\\x%02x', ord($1))/eg;
    my $entry = "$type\t$name\n";
    last if $written + length($entry) > $TEXT_BYTES;
    print $entry;
    $written += length($entry);
}
"""

SEARCH = r"""
my ($path, $pattern, $glob, $fallback_glob, $limit, $regex) = @ARGV;
die "Search target does not exist\n" unless -e $path;
my ($bytes, $matches) = (0, 0);
sub emit {
    my ($row) = @_;
    return 0 if $matches >= $limit || $bytes >= $TEXT_BYTES;
    print substr($row, 0, $TEXT_BYTES - $bytes);
    $bytes += length($row);
    $matches++;
    return $matches < $limit && $bytes < $TEXT_BYTES;
}
my ($rg) = grep { -f $_ && -x _ } map { "$_/rg" } split(/:/, $ENV{PATH} // '');
if ($rg) {
    my @options = ('--hidden', '--no-ignore', '--color=never', '--line-number', '--with-filename',
                   '--max-filesize', '16M', '--max-columns', '2048', '--max-columns-preview',
                   '--max-count', $limit);
    push @options, '--fixed-strings' unless $regex;
    push @options, '--glob', $glob if length($glob);
    push @options, map { ('--glob', "!**/$_/**") } qw(.git node_modules .venv __pycache__);
    open(my $output, '-|', $rg, @options, '--', $pattern, $path) or die "Cannot start rg: $!\n";
    my $abbreviated = 0;
    while (my $row = <$output>) { if (!emit($row)) { $abbreviated = 1; last } }
    close($output);
    die "rg failed\n" if !$abbreviated && $? != 0 && $? != 256;
    exit;
}
die "Regex search requires rg in the container\n" if $regex;
my $filter = length($fallback_glob) ? qr/$fallback_glob/ : undef;
my @ignore = ('-name', '.git', '-o', '-name', 'node_modules', '-o', '-name', '.venv', '-o', '-name', '__pycache__');
open(my $paths, '-|', 'find', $path, '(', '-type', 'd', '(', @ignore, ')', '-prune', ')',
     '-o', '-type', 'f', '-size', '-16777217c', '-print0') or die "Cannot start find: $!\n";
local $/ = "\0";
while ($matches < $limit && $bytes < $TEXT_BYTES && defined(my $entry = <$paths>)) {
    chomp($entry);
    my $base = basename($entry);
    my $relative = $entry =~ s/^\Q$path\E\///r;
    next if $filter && $relative !~ $filter && $base !~ $filter;
    sysopen(my $file, $entry, O_RDONLY | O_NONBLOCK | O_NOFOLLOW) or next;
    my $first = read($file, my $probe, 8192);
    next unless $first && index($probe, "\0") < 0;
    seek($file, 0, 0) or next;
    local $/ = "\n";
    while (my $line = <$file>) {
        last if index($line, "\0") >= 0;
        next if index($line, $pattern) < 0;
        chomp($line);
        last unless emit("$entry:$.:" . substr($line, 0, 2048) . "\n");
    }
    close($file);
}
close($paths);
"""

BASH = r"""
set -u
dir=$1
umask 077
mkdir -- "$dir" || exit
trap 'rm -rf -- "$dir"' EXIT
setsid --wait bash -c '
    printf "%s\n" "$$" > "$1/pid"
    exec timeout --kill-after=1s "$2" bash -c '"'"'
        ( bash -c "$2"; printf "%s" "$?" > "$1/status" ) \
            > >(tail -c 7169 > "$1/stdout") 2> >(tail -c 7169 > "$1/stderr")
        wait
    '"'"' bash "$1" "$3"
' bash "$dir" "$2" "$3" >/dev/null 2>&1
status=$?
if [[ $status == 124 || $status == 137 ]]; then
    printf '[null,"",""]\n'
    exit 0
fi
if [[ ! -f "$dir/status" ]]; then
    printf 'Bash wrapper failed with exit code %s\n' "$status"
    exit 1
fi
printf '[%s,"%s","%s"]\n' "$(cat "$dir/status")" \
    "$(base64 -w0 "$dir/stdout" 2>/dev/null)" "$(base64 -w0 "$dir/stderr" 2>/dev/null)"
"""

STOP_BASH = r"""
dir=$1
for ((attempt=0; attempt<20; attempt++)); do
    if [[ -s "$dir/pid" ]]; then
        read -r pid < "$dir/pid"
        if [[ $pid =~ ^[1-9][0-9]+$ ]]; then
            kill -KILL -- "-$pid" 2>/dev/null || true
        fi
        break
    fi
    sleep .1
done
"""
