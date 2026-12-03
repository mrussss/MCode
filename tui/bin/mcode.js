#!/usr/bin/env node

import { AgentApp } from "../dist/app.js";

function parseArgs() {
  const args = process.argv.slice(2);
  const options = {
    workspace: process.env.INIT_CWD || process.cwd(),
    model: undefined,
    thinking: undefined,
    mode: "review",
    continueSession: false,
    resume: undefined,
    sessionName: undefined,
    noSession: false,
    newSession: false,
    prompt: undefined,
    pythonExecutable: undefined,
  };

  function value(option, next) {
    if (!next || next.startsWith("-")) throw new Error(`${option} 缺少参数。`);
    return next;
  }

  for (let i = 0; i < args.length; i++) {
    const arg = args[i];
    if (arg === "-w" || arg === "--workspace") {
      options.workspace = value(arg, args[++i]);
    } else if (arg === "--python-executable") {
      options.pythonExecutable = value(arg, args[++i]);
    } else if (arg === "-m" || arg === "--model") {
      options.model = value(arg, args[++i]);
    } else if (arg === "--thinking") {
      options.thinking = value(arg, args[++i]);
    } else if (arg === "--mode") {
      options.mode = value(arg, args[++i]);
      if (!["review", "autonomous"].includes(options.mode)) {
        throw new Error("--mode 必须为 review 或 autonomous。");
      }
    } else if (arg === "-c" || arg === "--continue") {
      options.continueSession = true;
    } else if (arg === "-r" || arg === "--resume") {
      const next = args[i + 1];
      if (next && !next.startsWith("-")) {
        options.resume = value(arg, args[++i]);
      } else {
        options.resume = true;
      }
    } else if (arg === "-n" || arg === "--name") {
      options.sessionName = value(arg, args[++i]);
    } else if (arg === "--no-session") {
      options.noSession = true;
    } else if (arg === "--fullscreen") {
      options.tuiMode = "fullscreen";
    } else if (arg === "--new-session") {
      options.newSession = true;
    } else if (arg === "-h" || arg === "--help") {
      console.log(`
MCode · Terminal Coding Agent

Usage:
  mcode [options] [prompt]

Options:
  -c, --continue          续接最近一次历史会话
  -r, --resume [id]       启动时直接打开交互式会话选择器或恢复指定会话
  --new-session           强制开启全新会话 (默认)
  -n, --name <title>      启动时直接为该会话命名
  -m, --model <model>     指定模型名称
  --thinking <level>      DeepSeek 思考等级 off、low、high 或 max
  --no-session            仅在内存中保留本次会话
  -w, --workspace <dir>   指定工作区目录 (默认: 当前目录)
  --mode <mode>           权限模式 review（默认）或 autonomous
  --python-executable <p> 指定已准备好项目依赖的 Python 3.15
  --fullscreen            使用全屏和可滚动历史
  -h, --help              查看帮助说明
`);
      process.exit(0);
    } else if (arg === "--") {
      options.prompt = [options.prompt, ...args.slice(i + 1)].filter(Boolean).join(" ");
      break;
    } else if (arg.startsWith("-")) {
      throw new Error(`未知参数 ${arg}，使用 --help 查看选项。`);
    } else {
      options.prompt = [options.prompt, arg].filter(Boolean).join(" ");
    }
  }

  return options;
}

async function main() {
  const options = parseArgs();
  const app = new AgentApp(options);

  const stop = () => void app.stop();
  process.once("SIGINT", stop);
  process.once("SIGTERM", stop);

  try {
    await app.start();
  } catch (error) {
    await app.stop();
    throw error;
  }
}

main().catch((error) => {
  console.error(`MCode 启动失败 · ${error.message || String(error)}`);
  process.exitCode = 1;
});
