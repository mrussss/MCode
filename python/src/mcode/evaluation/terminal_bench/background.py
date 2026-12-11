"""通过容器进程组管理单个 Harbor trial 的后台任务。"""

import asyncio
import json
import shlex
from time import monotonic
from uuid import uuid4

from harbor.environments.base import BaseEnvironment

from mcode.coding.background import _MAX_RECORDS, _MAX_RUNNING, _TAIL_BYTES
from mcode.coding.tools.process import LOG_BYTES

from .capture import CAPTURE, SNAPSHOT, describe_capture

_WORKER = r"""
directory=$1
capture=$2
limit=$3
IFS= read -r identity < "/proc/$$/stat" || exit 1
read -ra fields <<< "${identity##*) }"
printf '%s %s\n' "$$" "${fields[19]}" > "$directory/leader.next"
mv -- "$directory/leader.next" "$directory/leader" || exit 1
[[ -f "$directory/cancelled" ]] && exit 0
exec 3> >(perl -e "$capture" -- "$directory/stdout" "$limit" "$5")
out=$!
exec 4> >(perl -e "$capture" -- "$directory/stderr" "$limit" "$5")
err=$!
bash -c "$4" >&3 2>&4 3>&- 4>&-
code=$?
exec 3>&- 4>&-
wait "$out" "$err"
printf '%s\n' "$code" > "$directory/status.next"
mv -- "$directory/status.next" "$directory/status"
"""

_START = r"""
umask 077
mkdir -p -- "${1%/*}" && mkdir -- "$1" || exit 1
setsid bash -c "$2" bash "$1" "$3" "$4" "$5" "$6" </dev/null >/dev/null 2>&1 &
"""

_ACTIVE = r"""
active() {
    local pid started identity
    local -a fields
    read -r pid started < "$directory/leader" || return 1
    [[ $pid =~ ^[1-9][0-9]*$ ]] || return 1
    IFS= read -r identity < "/proc/$pid/stat" || return 1
    read -ra fields <<< "${identity##*) }"
    [[ ${fields[0]} != Z && ${fields[2]} == "$pid" && ${fields[19]} == "$started" ]]
}
"""

_STATUS = r"""
directory=$1
if [[ -f "$directory/status" ]]; then
    read -r code < "$directory/status"
    state=failed
    [[ $code == 0 ]] && state=completed
elif [[ -f "$directory/cancelled" ]]; then
    state=cancelled
    code=-9
elif active 2>/dev/null || [[ ! -f "$directory/leader" ]]; then
    state=running
    code=null
else
    state=failed
    code=null
fi
printf '["%s",%s,%s,%s]\n' "$state" "$code" \
    "$(snapshot "$directory/stdout")" "$(snapshot "$directory/stderr")"
"""

_STOP = r"""
directory=$1
for ((attempt=0; attempt<25; attempt++)); do
    [[ -f "$directory/status" ]] && exit 0
    [[ -f "$directory/leader" ]] && break
    sleep .08
done
if active 2>/dev/null; then
    read -r pid started < "$directory/leader"
    if kill -KILL -- "-$pid"; then
        : > "$directory/cancelled"
        for ((attempt=0; attempt<25; attempt++)); do
            active 2>/dev/null || exit 0
            sleep .04
        done
        exit 1
    fi
elif [[ -d "$directory" && ! -f "$directory/leader" ]]; then
    : > "$directory/cancelled"
    if active 2>/dev/null; then
        read -r pid started < "$directory/leader"
        kill -KILL -- "-$pid" 2>/dev/null || true
    fi
fi
"""


class HarborBackgroundRunner:
    def __init__(self, environment: BaseEnvironment, cwd: str) -> None:
        self.environment = environment
        self.cwd = cwd
        self.root = f"/tmp/mcode-background-{uuid4().hex}"
        self.jobs: dict[str, str] = {}
        self.started: dict[str, float] = {}
        self.finished: dict[str, float] = {}
        self.lock = asyncio.Lock()

    async def _exec(self, script: str, *args: str) -> str:
        result = await self.environment.exec(
            shlex.join(["bash", "-c", script, "bash", *args]),
            cwd=self.cwd,
            timeout_sec=8,
        )
        if result.return_code:
            raise RuntimeError("Container background command failed")
        return result.stdout or ""

    async def start(self, command: str) -> str:
        async with self.lock:
            if sum(status == "running" for status in self.jobs.values()) >= _MAX_RUNNING:
                for job_id, status in tuple(self.jobs.items()):
                    if status == "running":
                        await self.status(job_id)
                if sum(status == "running" for status in self.jobs.values()) >= _MAX_RUNNING:
                    raise RuntimeError(f"At most {_MAX_RUNNING} background jobs can run at once")
            if len(self.jobs) >= _MAX_RECORDS:
                oldest = next(job_id for job_id, status in self.jobs.items() if status != "running")
                await self._exec('rm -rf -- "$1"', f"{self.root}/{oldest}")
                del self.jobs[oldest]
                self.started.pop(oldest)
                self.finished.pop(oldest, None)
            job_id = f"bg_{uuid4().hex}"
            directory = f"{self.root}/{job_id}"
            self.jobs[job_id] = "running"
            self.started[job_id] = monotonic()
            operation = asyncio.create_task(
                self._exec(_START, directory, _WORKER, CAPTURE, str(_TAIL_BYTES), command, str(LOG_BYTES))
            )
            try:
                await asyncio.shield(operation)
                await self._exec(
                    'for ((i=0; i<25; i++)); do [[ -s "$1/leader" ]] && exit 0; sleep .08; done; exit 1',
                    directory,
                )
            except Exception, asyncio.CancelledError:
                try:
                    await asyncio.shield(operation)
                    await self.cancel(job_id)
                except Exception:
                    # 保留记录，trial 取消时还可以再次尝试回收。
                    pass
                raise
            return job_id

    async def status(self, job_id: str) -> dict | None:
        if job_id not in self.jobs:
            return None
        directory = f"{self.root}/{job_id}"
        state, code, stdout, stderr = json.loads(await self._exec(_ACTIVE + SNAPSHOT + _STATUS, directory))
        now = monotonic()
        if state != "running":
            self.jobs[job_id] = state
            now = self.finished.setdefault(job_id, now)
        snapshot = {
            "job_id": job_id,
            "status": state,
            "exit_code": code,
            "elapsed_seconds": round(now - self.started[job_id], 3),
        }
        for field, payload in (("stdout", stdout), ("stderr", stderr)):
            snapshot.update(describe_capture(payload, field, directory, running=state == "running"))
        return snapshot

    async def wait(self, job_id: str, seconds: int) -> dict | None:
        clock = asyncio.get_running_loop().time
        deadline = clock() + seconds
        snapshot = await self.status(job_id)
        while snapshot is not None and snapshot["status"] == "running" and clock() < deadline:
            try:
                async with asyncio.timeout_at(deadline):
                    await asyncio.sleep(0.5)
                    snapshot = await self.status(job_id)
            except TimeoutError:
                break
        return snapshot

    async def cancel(self, job_id: str) -> dict | None:
        if job_id not in self.jobs:
            return None
        await self._exec(_ACTIVE + _STOP, f"{self.root}/{job_id}")
        return await self.status(job_id)

    async def abort(self) -> None:
        # 正常完成时允许验证器使用后台服务，Harbor 最后销毁 trial 容器。
        async with asyncio.TaskGroup() as group:
            for job_id, status in self.jobs.items():
                if status == "running":
                    group.create_task(self.cancel(job_id))
