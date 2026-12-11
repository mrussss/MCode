"""容器进程采集协议，返回有界预览及容器内日志引用。"""

import base64
from time import time

from mcode.coding.tools.process import OutputCapture

# 收集器持续排空管道，快照按节流间隔原子替换，单路原始日志有独立上限。
CAPTURE = r"""
use JSON::PP qw(encode_json);
use MIME::Base64 qw(encode_base64);
use Time::HiRes qw(time);
my ($file, $limit, $raw_limit) = @ARGV;
my ($head, $tail, $line) = ('', '', '');
my ($bytes, $logged, $seen, $saved) = (0, 0, 0, 0);
my %diagnostics;
my $log;
open($log, '>:raw', "$file.log") if $raw_limit;
sub snapshot {
    my ($complete) = @_;
    return unless open(my $out, '>:raw', "$file.next");
    my @lines = map { [encode_base64($_, ''), $diagnostics{$_}] } sort keys %diagnostics;
    my $data = [$bytes, $logged, $seen, $complete, encode_base64($head, ''), encode_base64($tail, ''), \@lines];
    if (print {$out} encode_json($data)) {
        if (close($out)) { rename("$file.next", $file); }
    }
}
while (1) {
    my $size = sysread(STDIN, my $chunk, 8192);
    last unless $size;
    $seen = time();
    $bytes += $size;
    my $remaining = int($limit / 2) - length($head);
    $head .= substr($chunk, 0, $remaining, '') if $remaining > 0;
    $tail = substr($tail . $chunk, -int($limit / 2));
    if ($log && $logged < $raw_limit) {
        my $length = $size < $raw_limit - $logged ? $size : $raw_limit - $logged;
        # 日志保留原始前缀。本轮被移入预览头部的字节仍须写入。
        my $prefix = $size - length($chunk);
        my $data = ($prefix ? substr($head, -$prefix) : '') . $chunk;
        my $written = syswrite($log, $data, $length);
        $logged += $written if defined $written;
        if (!defined($written) || $written != $length) { close($log); undef($log); }
    }
    my @lines = split(/\n/, $line . $chunk, -1);
    $line = substr(pop(@lines) // '', -192);
    for my $text (@lines) {
        next unless $text =~ /error|failed|traceback|exception|fatal|not found|denied/i;
        my $start = $-[0] > 48 ? $-[0] - 48 : 0;
        my $excerpt = substr($text, $start, 192);
        $diagnostics{$excerpt}++ if exists($diagnostics{$excerpt}) || keys(%diagnostics) < 3;
    }
    if ($seen - $saved >= 0.25) { snapshot(0); $saved = $seen; }
}
$diagnostics{$line}++ if keys(%diagnostics) < 3 && $line =~ /error|failed|traceback|exception|fatal|not found|denied/i;
snapshot(1);
"""

# 文件位于容器私有目录，始终返回有效 JSON，即使某一路没有产出。
SNAPSHOT = r"""
snapshot() {
    if [[ -s "$1" ]]; then
        cat -- "$1"
    else
        printf 'null'
    fi
}
"""


def describe_capture(payload: list | None, name: str, directory: str, *, running: bool = False,
                     logs: bool = True) -> dict:
    if payload is None:
        return {name: "", f"{name}_bytes": 0, f"{name}_truncated": False}
    size, logged, seen, complete, head, tail, lines = payload
    capture = OutputCapture(
        total_bytes=size,
        head=bytearray(base64.b64decode(head)),
        tail=bytearray(base64.b64decode(tail)),
        diagnostics={base64.b64decode(line): count for line, count in lines},
        incomplete=not (complete or running),
    )
    result = {name: capture.text(), f"{name}_bytes": size, f"{name}_truncated": capture.truncated}
    if seen and running:
        result[f"{name}_idle_seconds"] = max(0, round(time() - seen, 3))
    if logs and logged and capture.truncated:
        result[f"{name}_log"] = f"{directory}/{name}.log"
        result[f"{name}_log_bytes"] = logged
        result[f"{name}_log_truncated"] = logged < size or capture.incomplete
    return result
