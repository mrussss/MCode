import { Container, SelectList, Text } from "@earendil-works/pi-tui";
import type { PermissionDecision, PermissionRequestEvent } from "../protocol.js";
import { theme } from "../theme/theme.js";

/** 展示经 Runtime 筛选的工具审批信息，并把决定交回调用方。 */
export class PermissionPrompt extends Container {
  private readonly choices: SelectList;
  public readonly capturesViewportInput = true;

  constructor(request: PermissionRequestEvent, onDecision: (decision: PermissionDecision) => void) {
    super();
    const safe = (value: string) => value.replace(/[\p{Cc}\p{Cf}]/gu, " ");
    const heading = `工具审批 · ${safe(request.tool_name)}`;
    const details = [safe(request.summary), request.target && safe(request.target)].filter(Boolean).join("\n");
    this.addChild(new Text(`${heading}\n${details}`, 1, 0));

    this.choices = new SelectList([
      { value: "deny", label: "拒绝" },
      { value: "allow", label: "允许本次调用" },
    ], 2, {
      selectedPrefix: (text) => theme.fg("accent", text),
      selectedText: (text) => theme.fg("accent", text),
      description: (text) => theme.fg("muted", text),
      scrollInfo: (text) => theme.fg("muted", text),
      noMatch: (text) => theme.fg("muted", text),
    });
    this.choices.onSelect = ({ value }) => onDecision(value === "allow" ? "allow" : "deny");
    this.choices.onCancel = () => onDecision("deny");
    this.addChild(this.choices);
  }

  public handleInput(input: string): void {
    this.choices.handleInput(input);
  }
}
