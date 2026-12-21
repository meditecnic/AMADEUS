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
import "@fontsource/noto-serif-jp/400.css";
import "./App.css";
import "./workstation/workstation.css";
import "./workstation/pages.css";

// A large window shows the sheet zoomed, not a strip of it (windowFit.ts).
fitWindow();

ReactDOM.createRoot(document.getElementById("root") as HTMLElement).render(
  <React.StrictMode>
    <LocalBackendGate><App /></LocalBackendGate>
  </React.StrictMode>,
);
