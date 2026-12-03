import type { SessionTree } from "../bridge/kernel-bridge.js";
import { SessionSelectorComponent, type SessionItem } from "../components/session-selector.js";
import { ThemeSelectorComponent } from "../components/theme-selector.js";
import { TreeSelectorComponent, type TreeNode } from "../components/tree-selector.js";
import { UserMessageSelectorComponent, type UserMessageItem } from "../components/user-message-selector.js";
import { theme } from "../theme/theme.js";
import { displayMessageContent } from "./event-dispatcher.js";
import type { InteractiveMode } from "./interactive-mode.js";

export function openSessionSelector(mode: InteractiveMode): void {
  mode.showSelector((done) => {
    const selector = new SessionSelectorComponent(
      async () => {
        const { sessions } = await mode.bridge.listSessions();
        return sessions.map((session) => ({
          id: session.session_id,
          name: session.title || session.session_id,
          modified: Date.parse(session.updated_at) / 1000,
        }));
      },
      async (session: SessionItem) => {
        done();
        try {
          const history = await mode.bridge.resumeSession(session.id);
          mode.renderSessionHistory(history, `已恢复会话 · ${history.session_name || session.id}`);
        } catch (error) {
          mode.appendErrorMessage(error);
        }
      },
      () => done(),
      () => mode.ui.requestRender(),
      mode.sessionId,
      async (sessionToDelete: SessionItem) => {
        try {
          await mode.bridge.deleteSession(sessionToDelete.id);
          mode.appendSystemNotice(
            `✓ 已成功删除历史会话: \`${sessionToDelete.name || sessionToDelete.id}\``,
          );
        } catch (err: unknown) {
          const msg = err instanceof Error ? err.message : String(err);
          mode.appendErrorMessage(`删除会话失败: ${msg}`);
        }
      },
    );
    return { component: selector, focus: selector };
  });
}

export function openThemeSelector(mode: InteractiveMode): void {
  const curTheme = theme.currentThemeName;
  mode.showSelector((done) => {
    const selector = new ThemeSelectorComponent(
      curTheme,
      ["dark", "light"],
      (themeName: string) => {
        done();
        theme.setTheme(themeName);
        mode.ui.requestRender(true);
        mode.appendSystemNotice(`✓ 主题已切换至: ${themeName}`);
        mode.ui.requestRender();
      },
      () => {
        theme.setTheme(curTheme);
        done();
        mode.ui.requestRender(true);
      },
      (previewTheme: string) => {
        theme.setTheme(previewTheme);
        mode.ui.requestRender(true);
      },
    );
    return { component: selector, focus: selector };
  });
}

/**
 * 唤起会话 DAG 拓扑分支树选择器 (Tree Selector)
 */
export function openTreeSelector(mode: InteractiveMode): void {
  mode.showSelector((done) => {
    const selector = new TreeSelectorComponent(
      async () => {
        try {
          return treeNodes(await mode.bridge.getTree());
        } catch (error) {
          mode.appendErrorMessage(error);
          return [];
        }
      },
      async (node: TreeNode) => {
        done();
        try {
          const history = await mode.bridge.rewindSession(node.id);
          mode.renderSessionHistory(history, `已回退至节点 · ${node.id}`);
        } catch (error) {
          mode.appendErrorMessage(error);
        }
      },
      () => done(),
      undefined,
      () => mode.ui.requestRender(),
    );
    return { component: selector, focus: selector };
  });
}

/**
 * 唤起历史消息分叉选择器 (Fork Selector)
 */
export async function openForkSelector(mode: InteractiveMode): Promise<void> {
  const userMessages: UserMessageItem[] = [];
  try {
    for (const node of treeNodes(await mode.bridge.getTree())) {
      if (node.role === "user") userMessages.push({ id: node.id, text: node.preview || node.id });
    }
  } catch (error) {
    mode.appendErrorMessage(error);
    return;
  }

  if (userMessages.length === 0) {
    mode.appendSystemNotice("当前会话暂无历史用户消息可供分叉。");
    return;
  }

  mode.showSelector((done) => {
    const selector = new UserMessageSelectorComponent(
      userMessages,
      async (msg: UserMessageItem) => {
        done();
        try {
          const { branch } = await mode.bridge.forkSession(msg.id);
          const history = await mode.bridge.switchBranch(branch.branch_id);
          mode.renderSessionHistory(history, `已创建并切换至分支 · ${branch.name}`);
        } catch (error) {
          mode.appendErrorMessage(error);
        }
      },
      () => done(),
    );
    return { component: selector, focus: selector };
  });
}


function treeNodes(tree: SessionTree): TreeNode[] {
  const parents = new Set(tree.entries.map((entry) => entry.parent_id));
  const entries = new Map(tree.entries.map((entry) => [entry.entry_id, entry]));
  const activeBranch = tree.branches.find((branch) => branch.branch_id === tree.info.active_branch_id);
  const activeEntries = new Set<string>();
  let id = activeBranch?.head_entry_id ?? null;
  while (id && !activeEntries.has(id)) {
    activeEntries.add(id);
    id = entries.get(id)?.parent_id ?? null;
  }
  return tree.entries.map((entry) => ({
    id: entry.entry_id,
    parent_id: entry.parent_id,
    role: entry.message?.role ?? "compaction",
    type: entry.record_type,
    preview: entry.message
      ? displayMessageContent(entry.message.content)
      : Object.values(entry.summary ?? {}).join(" "),
    is_leaf: !parents.has(entry.entry_id) || entry.entry_id === activeBranch?.head_entry_id,
    is_active: activeEntries.has(entry.entry_id),
    timestamp: Date.parse(entry.timestamp) / 1000,
  }));
}
