import { Container, Spacer, Text } from "@earendil-works/pi-tui";
import { theme } from "../theme/theme.js";

export class HeaderComponent extends Container {
  constructor(version = "0.1.0") {
    super();

    this.addChild(new Spacer(1));

    const logo =
      theme.bold(theme.fg("accent", "MCode")) +
      theme.fg("dim", ` v${version}`);

    const hints = [
      theme.fg("dim", "Esc") + theme.fg("muted", " interrupt"),
      theme.fg("dim", "Ctrl+C") + theme.fg("muted", " clear/exit"),
      theme.fg("dim", "/") + theme.fg("muted", " commands"),
      theme.fg("dim", "Ctrl+O") + theme.fg("muted", " expand"),
    ].join(theme.fg("muted", " · "));

    const content = `${logo}\n${hints}`;
    this.addChild(new Text(content, 1, 0));
    this.addChild(new Spacer(1));
  }
}
