import React from "react";
import ReactDOM from "react-dom/client";
import App from "./App";
import { LocalBackendGate } from "./LocalBackendGate";
import { fitWindow } from "./windowFit";
import "./design-system/motion.css";
import "./design-system/tokens.css";
// Bundled OFL display faces (no CDN): Latin serif for the wordmark and menu, CJK serif for headings and her name.
// Noto Serif CSS splits glyphs by unicode-range, so only the characters on screen are fetched.
import "@fontsource/eb-garamond/latin-400.css";
import "@fontsource/eb-garamond/latin-500.css";
import "@fontsource/eb-garamond/latin-400-italic.css";
import "@fontsource/noto-serif-sc/400.css";
import "@fontsource/noto-serif-jp/400.css";
import "./App.css";
import "./workstation/workstation.css";
import "./workstation/topbar.css";
import "./workstation/glyphs.css";
import "./workstation/sessions.css";
import "./workstation/entrance.css";
import "./workstation/conversation.css";
import "./workstation/stage.css";
import "./workstation/notices.css";
import "./workstation/pages.css";
// The drafting sheet under the workstation (design/references.md §4); after the workstation styles so it can restyle them.
import "./workstation/sheet.css";
// The observation log and its composer, on the sheet.
import "./workstation/log.css";
// Menus, the model picker, selects and confirm dialogs: slips laid on the sheet.
import "./workstation/slips.css";
import "./workstation/danger.state.css";
// The system page: an index of its sections and a ruled form for each.
import "./workstation/system.css";
import "./workstation/marks.css";
// Loaded at the end of the workstation layer stack so its input focus overrides the workstation styles.
import "./workstation/AssetPackGroup.css";

// A large window shows the sheet zoomed, not a strip of it (windowFit.ts).
fitWindow();

ReactDOM.createRoot(document.getElementById("root") as HTMLElement).render(
  <React.StrictMode>
    <LocalBackendGate><App /></LocalBackendGate>
  </React.StrictMode>,
);
