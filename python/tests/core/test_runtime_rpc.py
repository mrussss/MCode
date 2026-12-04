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


def test_model_switch_preserves_only_matching_calibration(tmp_path, monkeypatch):
    from mcode.context import ContextRequest

    monkeypatch.setenv("MCODE_PROVIDER", "deepseek")
    monkeypatch.setenv("MCODE_API_KEY", "offline-test")
    kernel = RpcKernel(StringIO(), store=SessionStore(tmp_path))

    async def exercise():
        async def activate(model):
            await kernel._initialize({"model": model, "no_session": True})
            return kernel._get_harness().context.estimator

        one = ContextRequest(provider="deepseek", model="one", messages=[])
        two = ContextRequest(provider="deepseek", model="two", messages=[])
        first = await activate("one")
        first.calibrate(one, {"input_tokens": 400}, 1000)
        switched = await activate("two")
        assert switched.adjusted(two, 1000) == 250
        switched.calibrate(two, {"input_tokens": 700}, 1000)
        restored = await activate("one")
        assert restored.adjusted(one, 1000) == 400
        assert restored.adjusted(two, 1000) == 700
        await kernel.handle('{"request_id": 1, "method": "shutdown", "params": {}}')

    asyncio.run(exercise())
