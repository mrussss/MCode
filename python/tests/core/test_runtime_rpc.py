import asyncio
import json
from io import StringIO

from mcode.harness.rpc import RpcKernel
from mcode.session import SessionStore


def test_explicit_resume_reopens_the_selected_log_and_recovers_a_run(tmp_path):
    async def exercise():
        output = StringIO()
        kernel = RpcKernel(output, store=SessionStore(tmp_path))
        request_id = 0

        async def call(method, **params):
            nonlocal request_id
            request_id += 1
            await kernel.handle(json.dumps({"request_id": request_id, "method": method, "params": params}))
            response = json.loads(output.getvalue().splitlines()[-1])
            assert response["request_id"] == request_id
            return response

        new = (await call("session_new", title="Resume"))["result"]
        selected = kernel._selected()
        await selected.start_run("unfinished")
        await selected.append_message(
            {"role": "user", "content": "saved"}, run_id="unfinished", commit_id="unfinished:0",
        )
        resumed = await call("session_resume", session_id=new["session_id"])
        assert resumed["success"]
        assert resumed["result"]["messages"] == [{"role": "user", "content": "saved"}]
        assert resumed["result"]["interrupted_runs"][0]["run_id"] == "unfinished"

        await call("shutdown")

    asyncio.run(exercise())
