import assert from "node:assert/strict";
import { EventEmitter, once } from "node:events";
import { createServer } from "node:http";
import { mkdtemp, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import { test } from "node:test";

import { AgentApp } from "../dist/app.js";
import { EventTranslator } from "../dist/bridge/event-translator.js";
import { KernelBridge } from "../dist/bridge/kernel-bridge.js";
import { PythonKernelClient } from "../dist/client.js";
import { PermissionPrompt } from "../dist/components/permission-prompt.js";
import { InteractiveMode } from "../dist/interactive/interactive-mode.js";

function sendDelta(response, content, finish = null) {
  const data = {
    id: "completion",
    object: "chat.completion.chunk",
    created: 1,
    model: "test-model",
    choices: [{ index: 0, delta: { content }, finish_reason: finish }],
  };
  response.write(`data: ${JSON.stringify(data)}\n\n`);
}

function text(event) {
  return event.message.content.filter((block) => block.type === "text").map((block) => block.text).join("");
}

test("shutdown rejects pending requests when the kernel stops answering", { timeout: 12_000 }, async (t) => {
  const directory = await mkdtemp(join(tmpdir(), "mcode-shutdown-"));
  const kernel = join(directory, "kernel.mjs");
  await writeFile(kernel, `#!/usr/bin/env node
import { createInterface } from "node:readline";
if (process.argv[2] === "-c") process.exit(0);
createInterface({ input: process.stdin }).on("line", (line) => {
  const request = JSON.parse(line);
  if (request.method === "initialize") {
    console.log(JSON.stringify({ id: request.id, result: { status: "ok" } }));
  }
});
setInterval(() => {}, 1000);
`, { mode: 0o700 });
  const client = new PythonKernelClient({ pythonExecutable: kernel });
  t.after(async () => {
    await client.shutdown();
    await rm(directory, { recursive: true, force: true });
  });
  await client.start();
  const rejected = assert.rejects(client.sendRequest("prompt"), /kernel ended|shut down/);
  await client.shutdown();
  await rejected;
});

test("the terminal translator drops stale deltas and clears discarded attempts", () => {
  const translator = new EventTranslator();
  translator.translate({ type: "message_start", attempt_id: 1 });
  translator.translate({ type: "message_update", attempt_id: 1, delta: "abandoned" });
  assert.equal(text({ message: translator.getCurrentAssistantMessage() }), "abandoned");
  const discarded = translator.translate({ type: "message_end", attempt_id: 1, status: "discarded" });
  assert.equal(discarded.attemptId, 1);
  assert.equal(text(discarded), "");
  assert.equal(translator.getCurrentAssistantMessage(), null);

  translator.translate({ type: "message_start", attempt_id: 2 });
  assert.equal(translator.translate({ type: "message_update", attempt_id: 1, delta: "late" }), null);
  assert.equal(translator.translate({ type: "message_end", attempt_id: 1, status: "discarded" }), null);
  const current = translator.translate({ type: "message_update", attempt_id: 2, delta: "fresh" });
  assert.equal(text(current), "fresh");
});

test("InteractiveMode discards abandoned text and sends each approval through the bridge", async (t) => {
  const client = new EventEmitter();
  const replies = [];
  client.sendRequest = async (method, params) => {
    replies.push({ method, params });
    return { accepted: true };
  };

  let input;
  const terminal = {
    columns: 100,
    rows: 30,
    kittyProtocolActive: false,
    start(onInput) { input = onInput; },
    stop() {},
    write() {},
    showCursor() {},
    hideCursor() {},
  };
  const mode = new InteractiveMode(new KernelBridge(client), { terminal });
  t.after(() => mode.stop());
  mode.init();
  mode.start();
  const emit = (event) => client.emit("event", event);

  emit({ type: "agent_start", run_id: "run" });
  emit({ type: "message_start", attempt_id: 1 });
  emit({ type: "message_update", attempt_id: 1, delta: "abandoned response" });
  assert.equal(mode.currentStreamingAssistant.getContentText(), "abandoned response");
  emit({ type: "message_end", attempt_id: 1, status: "discarded" });
  assert.doesNotMatch(mode.chatContainer.render(100).join("\n"), /abandoned response/);

  emit({ type: "message_start", attempt_id: 2 });
  emit({ type: "message_update", attempt_id: 2, delta: "live response" });
  assert.match(mode.chatContainer.render(100).join("\n"), /live response/);
  emit({ type: "message_end", attempt_id: 2, status: "committed", text: "final response" });
  assert.equal(mode.latestAssistantMessage.getContentText(), "final response");

  for (const id of ["first", "second"]) {
    emit({
      type: "permission_requested", run_id: "run", tool_call_id: id, tool_name: "write",
      summary: `Write ${id}`, target: id,
    });
  }
  assert.match(mode.activeSelectorComponent.render(100).join("\n"), /Write first/);
  input("\x1b[B");
  input("\r");
  assert.match(mode.activeSelectorComponent.render(100).join("\n"), /Write second/);
  input("\x1b");
  assert.equal(mode.activeSelectorComponent, undefined);
  assert.deepEqual(replies, [
    { method: "permission_reply", params: { run_id: "run", tool_call_id: "first", decision: "allow" } },
    { method: "permission_reply", params: { run_id: "run", tool_call_id: "second", decision: "deny" } },
  ]);
});

test("DeepSeek thinking changes reach the API and preserve reasoning through tool calls", { timeout: 15000 }, async (t) => {
  const requests = [];
  const server = createServer(async (request, response) => {
    let raw = "";
    for await (const chunk of request) raw += chunk;
    requests.push(JSON.parse(raw));
    response.writeHead(200, { "content-type": "text/event-stream" });
    if (requests.length === 1) {
      const data = {
        id: "completion",
        object: "chat.completion.chunk",
        created: 1,
        model: "deepseek-flash",
        choices: [{
          index: 0,
          delta: {
            reasoning_content: "Find the workspace contents",
            tool_calls: [{
              index: 0, id: "list", type: "function",
              function: { name: "ls", arguments: '{"path":"."}' },
            }],
          },
          finish_reason: "tool_calls",
        }],
      };
      response.write(`data: ${JSON.stringify(data)}\n\n`);
    } else {
      sendDelta(response, "done", "stop");
    }
    response.end("data: [DONE]\n\n");
  });
  server.listen(0, "127.0.0.1");
  await once(server, "listening");
  t.after(() => {
    server.closeAllConnections();
    server.close();
  });
  const workspace = await mkdtemp(join(tmpdir(), "mcode-thinking-"));
  const env = {
    MCODE_PROVIDER: "deepseek",
    MCODE_THINKING: "low",
    MCODE_BASE_URL: `http://127.0.0.1:${server.address().port}`,
    MCODE_API_KEY: "local-test-key",
    MCODE_USER_SKILLS_DIR: join(workspace, "skills"),
    NO_PROXY: "127.0.0.1",
  };
  const previous = Object.fromEntries(Object.keys(env).map((key) => [key, process.env[key]]));
  Object.assign(process.env, env);
  const app = new AgentApp({
    model: "deepseek-flash",
    noSession: true,
    workspace,
    terminal: {
      columns: 100,
      rows: 30,
      kittyProtocolActive: false,
      start() {},
      stop() {},
      write() {},
      showCursor() {},
      hideCursor() {},
    },
  });
  t.after(async () => {
    await app.stop();
    for (const [key, value] of Object.entries(previous)) {
      if (value === undefined) delete process.env[key];
      else process.env[key] = value;
    }
    await rm(workspace, { recursive: true, force: true });
  });

  await app.start();
  const mode = app.interactiveMode;
  assert.match(mode.footer.render(100).join("\n"), /deepseek-flash.*low/);
  await mode.handleUserInput("List the workspace.");
  assert.deepEqual(requests.map((request) => request.reasoning_effort), ["low", "low"]);
  const priorToolCall = requests[1].messages.find((message) => message.tool_calls);
  assert.equal(priorToolCall.reasoning_content, "Find the workspace contents");
  assert.equal(requests[1].messages.at(-1).role, "tool");

  await mode.handleSlashCommand("/thinking off");
  assert.match(mode.footer.render(100).join("\n"), /deepseek-flash.*off/);
  await mode.handleUserInput("Answer without thinking.");
  assert.equal(requests.at(-1).reasoning_effort, "none");
  await assert.rejects(app.bridge.setThinking("invalid"), /off, low, high, or max/);
  assert.deepEqual(await app.bridge.setThinking(), { thinking_level: "none" });

  await mode.handleSlashCommand("/thinking max");
  await mode.handleUserInput("Think at maximum effort.");
  assert.equal(requests.at(-1).reasoning_effort, "max");
  assert.match(mode.footer.render(100).join("\n"), /deepseek-flash.*max/);
  await app.bridge.switchModel("test-model", "openai");
  await assert.rejects(app.bridge.setThinking("high"), /DeepSeek/);
  assert.deepEqual(await app.bridge.setThinking(), { thinking_level: null });
  await mode.handleUserInput("Answer using the OpenAI provider.");
  assert.equal(requests.at(-1).reasoning_effort, undefined);
});

test("TUI, RPC, Harness and the OpenAI adapter retry and cancel a real SSE stream", { timeout: 15000 }, async (t) => {
  const seenRequests = [];
  let cancelledConnectionClosed;
  const cancellationClosed = new Promise((resolve) => { cancelledConnectionClosed = resolve; });

  const server = createServer(async (request, response) => {
    let raw = "";
    for await (const chunk of request) raw += chunk;
    seenRequests.push(JSON.parse(raw));
    if (seenRequests.length === 2) {
      response.writeHead(503, { "content-type": "application/json", "retry-after": "0" });
      response.end(JSON.stringify({ error: { message: "Service unavailable" } }));
      return;
    }
    response.writeHead(200, { "content-type": "text/event-stream" });
    if (seenRequests.length === 1) {
      sendDelta(response, "discard this");
      response.end(); // 收到 EOF 时供应商尚未发送结束原因。
    } else if (seenRequests.length === 3) {
      sendDelta(response, "final answer", "stop");
      response.end("data: [DONE]\n\n");
    } else if (seenRequests.length === 4) {
      response.on("close", cancelledConnectionClosed);
      sendDelta(response, "waiting");
    } else if (seenRequests.length === 6) {
      const data = {
        id: "completion",
        object: "chat.completion.chunk",
        created: 1,
        model: "test-model",
        choices: [{
          index: 0,
          delta: { tool_calls: [{
            index: 0, id: "task-approval", type: "function",
            function: { name: "todo", arguments: JSON.stringify({ action: "create", title: "Review" }) },
          }] },
          finish_reason: "tool_calls",
        }],
      };
      response.end(`data: ${JSON.stringify(data)}\n\ndata: [DONE]\n\n`);
    } else {
      sendDelta(response, "resumed answer", "stop");
      response.end("data: [DONE]\n\n");
    }
  });

  server.listen(0, "127.0.0.1");
  await once(server, "listening");
  t.after(() => {
    server.closeAllConnections();
    server.close();
  });
  const sessionDir = await mkdtemp(join(tmpdir(), "mcode-tui-"));
  const env = {
    MCODE_PROVIDER: "openai",
    MCODE_BASE_URL: `http://127.0.0.1:${server.address().port}`,
    MCODE_API_KEY: "local-test-key",
    MCODE_SESSION_DIR: sessionDir,
    MCODE_USER_SKILLS_DIR: join(sessionDir, "skills"),
    NO_PROXY: "127.0.0.1",
  };
  const previous = Object.fromEntries(Object.keys(env).map((key) => [key, process.env[key]]));
  Object.assign(process.env, env);
  t.after(async () => {
    for (const [key, value] of Object.entries(previous)) {
      if (value === undefined) delete process.env[key];
      else process.env[key] = value;
    }
    await rm(sessionDir, { recursive: true, force: true });
  });

  const pythonProject = fileURLToPath(new URL("../../python/", import.meta.url));
  const client = new PythonKernelClient({ model: "test-model", pythonProject });
  const bridge = new KernelBridge(client);
  const translator = bridge.translator;
  const events = [];
  let waiting;
  const reachedWaiting = new Promise((resolve) => { waiting = resolve; });
  const unsubscribe = bridge.subscribe((event) => {
    events.push({ event, pending: translator.getCurrentAssistantMessage() });
    if (event.type === "message_update" && text(event) === "waiting") waiting();
  });
  const clientErrors = [];
  client.on("error", (error) => clientErrors.push(error));
  t.after(async () => {
    unsubscribe();
    await client.shutdown();
  });

  const initial = await client.start();
  assert.equal(initial.model, "test-model");
  assert.equal(initial.mode, "review");
  assert.deepEqual(await client.start(), initial);
  const invalidClient = new PythonKernelClient({
    model: "test-model", workspace: join(sessionDir, "missing"), pythonProject,
  });
  t.after(() => invalidClient.shutdown());
  await assert.rejects(invalidClient.start(), /Invalid workspace directory/);
  await assert.rejects(invalidClient.start(), /Invalid workspace directory/);
  assert.match(initial.session_id, /^[\da-f-]{36}$/);
  assert.equal((await bridge.prompt("first")).status, "completed");
  assert.equal(seenRequests.length, 3);
  assert.ok(seenRequests.every(({ messages }) => (
    messages.length === 2 && messages[0].role === "system" && messages[1].content === "first"
  )));
  assert.deepEqual(seenRequests[0].tools.map(({ function: tool }) => tool.name).sort(),
    ["background_kill", "background_status", "bash", "edit", "ls", "read", "search", "write"]);
  const attemptEnds = events.filter(({ event }) => event.type === "message_end");
  assert.deepEqual(attemptEnds.map(({ event }) => [event.attemptId, event.status, text(event)]), [
    [1, "discarded", ""], [2, "discarded", ""], [3, "committed", "final answer"],
  ]);
  assert.ok(attemptEnds.every(({ pending }) => pending === null));
  assert.equal(events.filter(({ event }) => event.type === "auto_retry_start").length, 1);
  assert.equal(events.filter(({ event }) => event.type === "auto_retry_end").length, 1);

  const second = bridge.prompt("second");
  await reachedWaiting;
  assert.deepEqual(await bridge.steer("discard queued steering"), { queued: true });
  assert.deepEqual(await bridge.followUp("discard queued follow-up"), { queued: true });
  assert.deepEqual(await bridge.abort(), { aborted: true });
  assert.equal((await second).status, "cancelled");
  await cancellationClosed;
  assert.equal(seenRequests.length, 4);
  const history = await bridge.getSessionHistory();
  assert.deepEqual(history.messages.map((message) => message.content), [
    "first", "final answer", "second",
  ]);
  assert.ok(events.some(({ event }) => event.event_type === "assistant_message_committed"
    && event.session_id === initial.session_id && event.event_id && event.run_id));
  assert.deepEqual(clientErrors, []);

  const shuttingDown = client.shutdown();
  assert.equal(client.shutdown(), shuttingDown);
  await shuttingDown;
  await assert.rejects(client.sendRequest("session_list"), /not running/);
  const resumedClient = new PythonKernelClient({
    model: "test-model", pythonProject, resume: initial.session_id, enableTasks: true,
  });
  const resumedBridge = new KernelBridge(resumedClient);
  try {
    assert.deepEqual((await resumedClient.start()).messages, history.messages);
    const anchor = history.entries[1].entry_id;
    const fork = (await resumedBridge.forkSession(anchor, "alternate")).branch;
    assert.equal((await resumedBridge.listBranches()).active_branch_id, initial.branch.branch_id);
    assert.equal((await resumedBridge.switchBranch(fork.branch_id)).messages.length, 2);
    assert.equal((await resumedBridge.prompt("resuming")).final_text, "resumed answer");
    assert.deepEqual(seenRequests.at(-1).messages.filter(({ role }) => role !== "system").map(({ content }) => content), [
      "first", "final answer", "resuming",
    ]);
    assert.equal((await resumedBridge.getSessionHistory(initial.branch.branch_id)).messages.length, 3);
    assert.equal((await resumedBridge.rewindSession(anchor)).messages.length, 2);
    const tree = await resumedBridge.getTree();
    assert.equal(tree.branches.length, 3);
    assert.equal(tree.entries.length, 5);
    const another = await resumedBridge.newSession({ title: "New" });
    assert.equal((await resumedBridge.listSessions()).sessions.length, 2);
    assert.deepEqual(await resumedBridge.deleteSession(another.session_id), { deleted: true });
    await assert.rejects(resumedBridge.resumeSession(another.session_id),
      (error) => error.data?.kind === "SessionNotFoundError");

    await resumedBridge.resumeSession(initial.session_id);
    const approvalEvent = new Promise((resolve) => {
      const detach = resumedBridge.subscribe((event) => {
        if (event.type === "permission_requested") {
          detach();
          resolve(event);
        }
      });
    });
    const ongoing = resumedBridge.prompt("Create a task");
    const approval = await approvalEvent;
    assert.equal(approval.tool_call_id, "task-approval");
    assert.equal(approval.tool_name, "todo");
    assert.equal(seenRequests.length, 6);
    const selected = await new Promise((resolve) => {
      const prompt = new PermissionPrompt(approval, resolve);
      assert.ok(prompt.render(80).some((line) => line.includes("工具审批")));
      prompt.handleInput("\x1b[B");
      prompt.handleInput("\r");
    });
    assert.equal(selected, "allow");
    assert.deepEqual(await resumedBridge.replyToPermission(approval, selected), { accepted: true });
    assert.equal((await ongoing).status, "completed");
    assert.equal(JSON.parse(seenRequests[6].messages.at(-1).content)[0].title, "Review");
    assert.deepEqual(await resumedBridge.replyToPermission(approval, "allow"), { accepted: false });
  } finally {
    await resumedClient.shutdown();
  }
});
