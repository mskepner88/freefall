"""HTML/CSS/JS template for the local Freefall Meeting Mode panel (`/panel`).

Zero external CDN dependencies so the panel works 100% offline/local on the
loopback/Tailscale brain and renders cleanly inside macOS WKWebView and browsers.
"""

from __future__ import annotations

PANEL_HTML = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Freefall Meeting</title>
<style>
  :root {
    --bg: #101217;
    --surface: #171a21;
    --surface-2: #1e222c;
    --surface-3: #252a36;
    --border: rgba(255, 255, 255, 0.09);
    --border-strong: rgba(255, 255, 255, 0.16);
    --text: #eef1f6;
    --text-soft: #cfd6e2;
    --muted: #8b95a7;
    --accent: #5b9dff;
    --accent-bg: rgba(91, 157, 255, 0.14);
    --accent-border: rgba(91, 157, 255, 0.38);
    --ok: #34d399;
    --ok-bg: rgba(52, 211, 153, 0.13);
    --ok-border: rgba(52, 211, 153, 0.36);
    --warn: #fbbf24;
    --warn-bg: rgba(251, 191, 36, 0.13);
    --warn-border: rgba(251, 191, 36, 0.36);
    --err: #f87171;
    --err-bg: rgba(248, 113, 113, 0.13);
    --err-border: rgba(248, 113, 113, 0.36);
    --radius: 12px;
    --radius-sm: 8px;
  }
  * { box-sizing: border-box; }
  html, body { height: 100%; }
  body {
    margin: 0;
    font-family: -apple-system, BlinkMacSystemFont, "SF Pro Text", "Segoe UI", Roboto, sans-serif;
    font-size: 14px;
    background: var(--bg);
    color: var(--text);
    line-height: 1.55;
    display: flex;
    flex-direction: column;
    -webkit-font-smoothing: antialiased;
  }

  /* Top Header */
  header {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 14px;
    padding: 12px 20px;
    background: rgba(23, 26, 33, 0.92);
    backdrop-filter: blur(12px);
    -webkit-backdrop-filter: blur(12px);
    border-bottom: 1px solid var(--border);
    position: sticky;
    top: 0;
    z-index: 20;
    flex-wrap: wrap;
  }
  .brand {
    display: flex;
    align-items: center;
    gap: 10px;
  }
  .brand-dot {
    width: 9px;
    height: 9px;
    border-radius: 999px;
    background: var(--muted);
    flex-shrink: 0;
  }
  .brand-dot.live { background: var(--ok); box-shadow: 0 0 0 3px rgba(52, 211, 153, 0.18); }
  .brand-dot.warn { background: var(--warn); }
  header h1 {
    font-size: 15px;
    font-weight: 600;
    margin: 0;
    letter-spacing: -0.01em;
  }
  .subtle-tag {
    font-size: 11px;
    font-weight: 500;
    color: var(--muted);
    padding: 2px 8px;
    border-radius: 999px;
    border: 1px solid var(--border);
    background: var(--surface-2);
  }

  /* Segmented Tab Bar */
  .tabs {
    display: inline-flex;
    align-items: center;
    gap: 4px;
    background: var(--bg);
    padding: 3px;
    border-radius: 10px;
    border: 1px solid var(--border);
  }
  .tab-btn {
    display: inline-flex;
    align-items: center;
    gap: 6px;
    border: 1px solid transparent;
    background: transparent;
    color: var(--muted);
    padding: 6px 13px;
    border-radius: 7px;
    font-size: 13px;
    font-weight: 500;
    cursor: pointer;
    transition: background 0.14s ease, color 0.14s ease;
  }
  .tab-btn:hover { color: var(--text); }
  .tab-btn.active {
    background: var(--surface-2);
    color: var(--text);
    border-color: var(--border);
  }
  .tab-count {
    font-size: 11px;
    font-weight: 600;
    padding: 0 6px;
    border-radius: 999px;
    background: var(--surface-3);
    color: var(--text-soft);
    min-width: 18px;
    text-align: center;
  }
  .tab-count.alert {
    background: var(--warn-bg);
    color: var(--warn);
  }

  .header-right {
    display: flex;
    align-items: center;
    gap: 10px;
  }
  .activity-chip {
    font-size: 12px;
    color: var(--muted);
    max-width: 220px;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  /* Shared Controls */
  button {
    font-family: inherit;
    cursor: pointer;
    border-radius: var(--radius-sm);
    padding: 6px 12px;
    font-size: 12.5px;
    font-weight: 500;
    border: 1px solid var(--border-strong);
    background: var(--surface-2);
    color: var(--text);
    display: inline-flex;
    align-items: center;
    gap: 6px;
    transition: background 0.12s ease, border-color 0.12s ease;
  }
  button:hover { background: var(--surface-3); }
  button.primary {
    background: var(--accent-bg);
    border-color: var(--accent-border);
    color: #b7d4ff;
  }
  button.primary:hover { background: rgba(91, 157, 255, 0.22); }
  button.approve {
    background: var(--ok-bg);
    border-color: var(--ok-border);
    color: #93f0ca;
  }
  button.approve:hover { background: rgba(52, 211, 153, 0.22); }
  button.reject {
    background: var(--err-bg);
    border-color: var(--err-border);
    color: #fca5a5;
  }
  button.reject:hover { background: rgba(248, 113, 113, 0.22); }
  button.ghost {
    background: transparent;
    border-color: transparent;
    color: var(--muted);
    padding: 4px 8px;
  }
  button.ghost:hover { color: var(--text); background: var(--surface-2); }
  button.sm { padding: 4px 9px; font-size: 12px; }

  input[type="text"], input:not([type]), textarea, select {
    font-family: inherit;
    background: var(--bg);
    color: var(--text);
    border: 1px solid var(--border-strong);
    border-radius: var(--radius-sm);
    padding: 7px 10px;
    font-size: 13px;
    outline: none;
  }
  input:focus, textarea:focus, select:focus {
    border-color: var(--accent-border);
  }
  textarea { min-height: 72px; resize: vertical; line-height: 1.5; }

  .pill {
    display: inline-flex;
    align-items: center;
    padding: 2px 8px;
    border-radius: 999px;
    font-size: 11px;
    font-weight: 600;
    letter-spacing: 0.01em;
    border: 1px solid var(--border);
    background: var(--surface-3);
    color: var(--text-soft);
  }
  .pill-ok { color: var(--ok); background: var(--ok-bg); border-color: var(--ok-border); }
  .pill-warn { color: var(--warn); background: var(--warn-bg); border-color: var(--warn-border); }
  .pill-err { color: var(--err); background: var(--err-bg); border-color: var(--err-border); }
  .pill-accent { color: #9cc4ff; background: var(--accent-bg); border-color: var(--accent-border); }

  /* Toast Banner */
  #toast {
    position: fixed;
    bottom: 20px;
    right: 20px;
    z-index: 40;
    font-size: 13px;
    color: var(--text);
    background: var(--surface-2);
    border: 1px solid var(--border-strong);
    border-radius: 10px;
    padding: 10px 14px;
    box-shadow: 0 12px 30px rgba(0, 0, 0, 0.45);
    display: none;
    max-width: 380px;
  }

  /* Tab Views */
  .view {
    display: none;
    flex: 1;
    min-height: 0;
    width: 100%;
    max-width: 1320px;
    margin: 0 auto;
    padding: 18px 20px 24px;
  }
  .view.active { display: flex; flex-direction: column; gap: 16px; }

  /* Live View Grid */
  .live-grid {
    display: grid;
    grid-template-columns: 1.3fr 0.9fr;
    gap: 16px;
    flex: 1;
    min-height: 0;
  }
  @media (max-width: 860px) {
    .live-grid { grid-template-columns: 1fr; }
  }

  .panel {
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: var(--radius);
    padding: 16px;
    display: flex;
    flex-direction: column;
    gap: 12px;
    min-height: 0;
  }
  .panel-head {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 10px;
    flex-wrap: wrap;
  }
  .panel-title {
    font-size: 14px;
    font-weight: 600;
    margin: 0;
    color: var(--text);
  }
  .panel-sub {
    font-size: 12px;
    color: var(--muted);
  }

  /* Transcript Stream */
  .transcript-scroll {
    flex: 1;
    min-height: 260px;
    max-height: calc(100vh - 230px);
    overflow-y: auto;
    display: flex;
    flex-direction: column;
    gap: 8px;
    padding-right: 4px;
  }
  .utt {
    padding: 10px 12px;
    border-radius: 10px;
    background: var(--surface-2);
    border: 1px solid var(--border);
    display: flex;
    flex-direction: column;
    gap: 4px;
  }
  .utt.is-me {
    background: rgba(91, 157, 255, 0.07);
    border-color: rgba(91, 157, 255, 0.2);
  }
  .utt-head {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
  }
  .speaker-chip {
    display: inline-flex;
    align-items: center;
    gap: 5px;
    font-size: 12px;
    font-weight: 600;
    padding: 2px 9px;
    border-radius: 999px;
    border: 1px solid var(--border);
    background: var(--surface-3);
    color: var(--text);
  }
  .speaker-chip.clickable { cursor: pointer; }
  .speaker-chip.clickable:hover { filter: brightness(1.14); }
  .speaker-chip.me { color: #93c5fd; background: rgba(91, 157, 255, 0.14); border-color: rgba(91, 157, 255, 0.34); }
  .speaker-chip.anon { color: #c4b5fd; background: rgba(167, 139, 250, 0.13); border-color: rgba(167, 139, 250, 0.35); }
  .speaker-chip.sp-0 { color: #6ee7b7; background: rgba(52, 211, 153, 0.12); border-color: rgba(52, 211, 153, 0.32); }
  .speaker-chip.sp-1 { color: #fcd34d; background: rgba(251, 191, 36, 0.12); border-color: rgba(251, 191, 36, 0.32); }
  .speaker-chip.sp-2 { color: #f9a8d4; background: rgba(244, 114, 182, 0.12); border-color: rgba(244, 114, 182, 0.32); }
  .speaker-chip.sp-3 { color: #67e8f9; background: rgba(34, 211, 238, 0.12); border-color: rgba(34, 211, 238, 0.32); }
  .speaker-chip.sp-4 { color: #fdba74; background: rgba(251, 146, 60, 0.12); border-color: rgba(251, 146, 60, 0.32); }

  .utt-time {
    font-size: 11px;
    color: var(--muted);
    font-variant-numeric: tabular-nums;
  }
  .utt-body {
    font-size: 14px;
    color: var(--text);
    line-height: 1.55;
    word-break: break-word;
  }
  .utt-divider {
    text-align: center;
    font-size: 12px;
    color: var(--muted);
    padding: 6px 0;
  }
  .utt-action {
    font-size: 12px;
    color: var(--muted);
    padding: 6px 10px;
    border-radius: 8px;
    background: var(--bg);
    border: 1px solid var(--border);
  }

  #live-partial {
    display: none;
    padding: 9px 12px;
    border-radius: 10px;
    background: var(--accent-bg);
    border: 1px solid var(--accent-border);
    color: #cfe2ff;
    font-size: 13.5px;
    line-height: 1.45;
  }

  /* Inline Speaker Bar & Rename Row */
  .speaker-bar {
    display: none;
    flex-wrap: wrap;
    align-items: center;
    gap: 6px;
  }
  .rename-row {
    display: none;
    align-items: center;
    gap: 8px;
    flex-wrap: wrap;
    padding: 10px 12px;
    border-radius: 10px;
    background: var(--surface-2);
    border: 1px solid var(--border-strong);
  }

  /* Action Cards */
  .stack {
    display: flex;
    flex-direction: column;
    gap: 10px;
  }
  .card {
    background: var(--surface-2);
    border: 1px solid var(--border);
    border-radius: 10px;
    padding: 12px 14px;
    display: flex;
    flex-direction: column;
    gap: 8px;
  }
  .card-head {
    display: flex;
    align-items: flex-start;
    justify-content: space-between;
    gap: 8px;
    flex-wrap: wrap;
  }
  .card-title { font-weight: 600; font-size: 14px; color: var(--text); }
  .card-meta { font-size: 12px; color: var(--muted); }
  .btn-row { display: flex; align-items: center; gap: 7px; flex-wrap: wrap; }
  .edit-form {
    display: flex;
    flex-direction: column;
    gap: 8px;
    padding-top: 8px;
    border-top: 1px solid var(--border);
  }
  .preview-box {
    font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
    font-size: 12px;
    max-height: 240px;
    overflow-y: auto;
    background: var(--bg);
    border: 1px solid var(--border);
    border-radius: var(--radius-sm);
    padding: 10px 12px;
    white-space: pre-wrap;
    color: var(--text-soft);
  }

  /* Rendered Markdown Typography */
  .md {
    font-size: 14px;
    line-height: 1.65;
    color: var(--text-soft);
    word-break: break-word;
  }
  .md > :first-child { margin-top: 0; }
  .md > :last-child { margin-bottom: 0; }
  .md h1 {
    font-size: 18px;
    font-weight: 650;
    color: var(--text);
    margin: 18px 0 8px;
    letter-spacing: -0.015em;
  }
  .md h2 {
    font-size: 15px;
    font-weight: 650;
    color: var(--text);
    margin: 16px 0 6px;
    padding-bottom: 4px;
    border-bottom: 1px solid var(--border);
  }
  .md h3 {
    font-size: 13.5px;
    font-weight: 600;
    color: var(--text);
    margin: 12px 0 4px;
  }
  .md p { margin: 0 0 10px; }
  .md ul, .md ol {
    margin: 0 0 12px;
    padding-left: 20px;
  }
  .md li { margin-bottom: 5px; }
  .md li::marker { color: var(--muted); }
  .md strong { color: var(--text); font-weight: 600; }
  .md code {
    font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
    font-size: 12.5px;
    background: var(--surface-3);
    border: 1px solid var(--border);
    padding: 1px 5px;
    border-radius: 5px;
    color: #dbeafe;
  }
  .md pre {
    background: var(--bg);
    border: 1px solid var(--border);
    border-radius: var(--radius-sm);
    padding: 10px 12px;
    overflow-x: auto;
    margin: 10px 0;
  }
  .md pre code {
    background: transparent;
    border: none;
    padding: 0;
    font-size: 12px;
  }
  .md blockquote {
    margin: 10px 0;
    padding: 9px 12px;
    background: var(--surface-2);
    border: 1px solid var(--border);
    border-radius: var(--radius-sm);
    color: var(--muted);
  }
  .md hr {
    border: none;
    border-top: 1px solid var(--border);
    margin: 14px 0;
  }
  .md a {
    color: var(--accent);
    text-decoration: none;
  }
  .md a:hover { text-decoration: underline; }

  /* Past Meetings Master-Detail Layout */
  .history-grid {
    display: grid;
    grid-template-columns: 310px 1fr;
    gap: 16px;
    flex: 1;
    min-height: 0;
  }
  @media (max-width: 820px) {
    .history-grid { grid-template-columns: 1fr; }
  }
  .session-list {
    display: flex;
    flex-direction: column;
    gap: 7px;
    overflow-y: auto;
    max-height: calc(100vh - 210px);
    padding-right: 2px;
  }
  .session-item {
    display: flex;
    flex-direction: column;
    align-items: flex-start;
    width: 100%;
    gap: 5px;
    padding: 11px 12px;
    border-radius: 10px;
    border: 1px solid var(--border);
    background: var(--surface-2);
    cursor: pointer;
    text-align: left;
    transition: background 0.12s ease, border-color 0.12s ease;
  }
  .session-item:hover { background: var(--surface-3); }
  .session-item.selected {
    background: var(--accent-bg);
    border-color: var(--accent-border);
  }
  .session-date {
    font-size: 13.5px;
    font-weight: 600;
    color: var(--text);
  }
  .session-preview {
    font-size: 12.5px;
    color: var(--muted);
    display: -webkit-box;
    -webkit-line-clamp: 2;
    -webkit-box-orient: vertical;
    overflow: hidden;
    line-height: 1.4;
  }
  .session-meta {
    display: flex;
    align-items: center;
    gap: 6px;
    flex-wrap: wrap;
    margin-top: 2px;
  }
  .detail-body {
    flex: 1;
    overflow-y: auto;
    max-height: calc(100vh - 220px);
    padding: 4px 4px 8px 0;
  }
  .sub-tabs {
    display: inline-flex;
    background: var(--bg);
    padding: 3px;
    border-radius: 8px;
    border: 1px solid var(--border);
    gap: 3px;
  }
  .sub-tab {
    border: 1px solid transparent;
    background: transparent;
    color: var(--muted);
    padding: 4px 11px;
    border-radius: 6px;
    font-size: 12px;
    font-weight: 500;
  }
  .sub-tab.active {
    background: var(--surface-2);
    color: var(--text);
    border-color: var(--border);
  }

  /* Voices Tab */
  .voices-grid {
    display: grid;
    grid-template-columns: 1fr 1fr;
    gap: 16px;
  }
  @media (max-width: 820px) {
    .voices-grid { grid-template-columns: 1fr; }
  }
  .voice-card {
    background: var(--surface-2);
    border: 1px solid var(--border);
    border-radius: 10px;
    padding: 12px 14px;
    display: flex;
    flex-direction: column;
    gap: 9px;
  }
  .voice-controls {
    display: flex;
    align-items: center;
    gap: 7px;
    flex-wrap: wrap;
  }
  .voice-controls input { flex: 1; min-width: 130px; }
  .voice-controls select { max-width: 170px; }

  /* Collapsible Safety Disclosure */
  details.safety-box {
    border: 1px solid var(--border);
    border-radius: 10px;
    background: var(--surface-2);
    padding: 10px 12px;
  }
  details.safety-box summary {
    cursor: pointer;
    font-size: 12.5px;
    font-weight: 600;
    color: var(--muted);
    display: flex;
    align-items: center;
    justify-content: space-between;
    list-style: none;
  }
  details.safety-box summary::-webkit-details-marker { display: none; }
  details.safety-box[open] summary { margin-bottom: 10px; color: var(--text); }

  /* Up Next Calendar Strip & Coach Bar */
  .cal-strip {
    display: none;
    align-items: center;
    justify-content: space-between;
    gap: 12px;
    flex-wrap: wrap;
    padding: 10px 14px;
    border-radius: var(--radius);
    background: var(--surface);
    border: 1px solid var(--border);
  }
  .cal-left {
    display: flex;
    align-items: center;
    gap: 10px;
    flex-wrap: wrap;
  }
  .cal-drawer {
    display: none;
    flex-direction: column;
    gap: 7px;
    width: 100%;
    padding-top: 10px;
    border-top: 1px solid var(--border);
  }
  .cal-row {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 10px;
    padding: 8px 10px;
    border-radius: var(--radius-sm);
    background: var(--surface-2);
    border: 1px solid var(--border);
    flex-wrap: wrap;
  }
  .coach-bar {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
    flex-wrap: wrap;
    padding: 10px 12px;
    border-radius: 10px;
    background: var(--surface-2);
    border: 1px solid var(--border);
  }
  .cue-bubble {
    display: none;
    padding: 9px 12px;
    border-radius: 9px;
    background: var(--accent-bg);
    border: 1px solid var(--accent-border);
    color: #dbeafe;
    font-size: 13px;
  }
  .suggest-row {
    display: none;
    align-items: center;
    gap: 6px;
    flex-wrap: wrap;
    width: 100%;
  }

  .empty-state {
    padding: 26px 18px;
    text-align: center;
    border-radius: 10px;
    border: 1px dashed var(--border-strong);
    color: var(--muted);
    font-size: 13px;
    line-height: 1.5;
  }
  .empty-state strong {
    display: block;
    color: var(--text-soft);
    font-weight: 600;
    margin-bottom: 4px;
  }
  .info-banner {
    font-size: 12.5px;
    color: var(--muted);
    background: var(--surface-2);
    border: 1px solid var(--border);
    border-radius: 10px;
    padding: 10px 14px;
  }
</style>
</head>
<body>
<header>
  <div class="brand">
    <span id="conn-dot" class="brand-dot"></span>
    <h1>Freefall Meeting</h1>
    <span class="subtle-tag">Drafts only</span>
  </div>

  <nav class="tabs" aria-label="Views">
    <button id="tab-live" class="tab-btn active" onclick="switchTab('live')">
      Live <span id="badge-actions" class="tab-count" style="display:none">0</span>
    </button>
    <button id="tab-history" class="tab-btn" onclick="switchTab('history')">
      Past Meetings <span id="badge-sessions" class="tab-count" style="display:none">0</span>
    </button>
    <button id="tab-voices" class="tab-btn" onclick="switchTab('voices')">
      Voices <span id="badge-voices" class="tab-count" style="display:none">0</span>
    </button>
  </nav>

  <div class="header-right">
    <span id="activity-text" class="activity-chip">Connecting...</span>
    <button class="primary sm" onclick="generateSummary()">Generate Recap</button>
  </div>
</header>

<div id="toast" role="status" aria-live="polite"></div>

<!-- TAB 1: LIVE MEETING -->
<main id="view-live" class="view active">
  <div id="calendar-strip" class="cal-strip">
    <div class="cal-left">
      <span id="cal-badge" class="pill pill-accent">Up Next</span>
      <span id="cal-title" style="font-weight:600; font-size:13.5px;"></span>
      <span id="cal-meta" class="card-meta"></span>
    </div>
    <div class="btn-row">
      <a id="cal-join" href="#" target="_blank" rel="noopener" style="display:none; text-decoration:none;"><button class="primary sm" type="button">Join Call</button></a>
      <button id="cal-toggle-btn" class="sm" type="button" onclick="toggleCalendarDrawer()">Schedule</button>
    </div>
    <div id="cal-drawer" class="cal-drawer"></div>
  </div>

  <div class="live-grid">
    <section class="panel">
      <div class="panel-head">
        <div>
          <h2 class="panel-title">Live Transcript</h2>
          <div id="session-label" class="panel-sub">Current session</div>
        </div>
        <input id="live-filter" type="text" placeholder="Filter transcript..." oninput="renderNotes()" style="width:190px; padding:5px 9px; font-size:12.5px;">
      </div>

      <div id="speakers-bar" class="speaker-bar"></div>
      <div id="people-bar" class="speaker-bar" style="display:flex;">
        <span class="card-meta">Tag people:</span>
        <span id="people-chips" style="display:inline-flex; flex-wrap:wrap; gap:6px;"></span>
        <input id="add-person-input" type="text" placeholder="+ Add name..." onkeydown="if(event.key==='Enter')addMeetingPerson()" style="width:125px; padding:3px 8px; font-size:12px;">
      </div>
      <div id="rename-row" class="rename-row">
        <span id="rename-prompt" class="card-meta" style="font-weight:600; color:var(--text);"></span>
        <input id="rename-input" type="text" placeholder="Who spoke? (e.g. Ian or Linda)" onkeydown="if(event.key==='Enter')submitRename()">
        <select id="rename-merge-select" onchange="onMergePick()" style="display:none"></select>
        <button id="btn-save-line" class="approve sm" onclick="submitRename('line')">Tag &amp; Learn Voice</button>
        <button id="btn-save-all" class="primary sm" style="display:none" onclick="submitRename('all')">Rename All</button>
        <button class="sm" onclick="cancelRename()">Cancel</button>
        <div id="rename-suggestions" class="suggest-row"></div>
      </div>

      <div id="notes-box" class="transcript-scroll"></div>
      <div id="live-partial"></div>
    </section>

    <section class="panel" style="overflow-y:auto; max-height:calc(100vh - 104px);">
      <div id="summary-section" style="display:none; flex-direction:column; gap:10px; padding-bottom:12px; border-bottom:1px solid var(--border);">
        <div class="panel-head">
          <h2 class="panel-title">Meeting Recap</h2>
          <div class="btn-row">
            <button class="sm" onclick="copySummary()">Copy Markdown</button>
            <button class="ghost sm" onclick="document.getElementById('summary-section').style.display='none'">Hide</button>
          </div>
        </div>
        <div id="summary-box" class="md"></div>
      </div>

      <div class="coach-bar">
        <div class="btn-row">
          <span class="card-meta" style="font-weight:600; color:var(--text-soft);">Earbuds Coach</span>
          <select id="coach-mode-select" onchange="setCoachMode(this.value)" style="padding:4px 8px; font-size:12px;">
            <option value="off">Off (Silent)</option>
            <option value="fact">Fact Corrections</option>
            <option value="ask">Sharp Questions</option>
            <option value="serious">Executive Producer</option>
            <option value="funny">Dry Wit</option>
            <option value="story">Story Opener</option>
          </select>
        </div>
        <button class="sm" type="button" onclick="nudgeCoach()">Whisper a Line</button>
      </div>
      <div id="latest-cue" class="cue-bubble"></div>

      <div id="factcheck-section" style="display:flex; flex-direction:column; gap:8px;">
        <div class="panel-head">
          <div>
            <h2 class="panel-title">Live Fact Checks</h2>
            <div class="panel-sub">Flags verifiable claims and contradictions in real time</div>
          </div>
          <span id="factcheck-count" class="pill">0</span>
        </div>
        <div id="factcheck-list" class="stack"></div>
      </div>

      <div class="panel-head" style="padding-top:4px; border-top:1px solid var(--border);">
        <div>
          <h2 class="panel-title">Actions &amp; Drafts</h2>
          <div class="panel-sub">Nothing runs without your approval</div>
        </div>
      </div>
      <div id="actions-list" class="stack"></div>

      <details id="safety-disclosure" class="safety-box">
        <summary>
          <span>Safety Checks</span>
          <span id="safety-count" class="pill">0</span>
        </summary>
        <div id="safety-list" class="stack"></div>
      </details>
    </section>
  </div>
</main>

<!-- TAB 2: PAST MEETINGS -->
<main id="view-history" class="view">
  <div class="history-grid">
    <section class="panel">
      <div class="panel-head">
        <h2 class="panel-title">Recorded Meetings</h2>
        <button class="ghost sm" onclick="loadSessionsList()">Refresh</button>
      </div>
      <input id="history-filter" type="text" placeholder="Search meetings..." oninput="renderSessionsList()">
      <div id="history-list" class="session-list"></div>
    </section>

    <section class="panel">
      <div id="history-empty" class="empty-state" style="margin:auto 0;">
        <strong>Select a meeting</strong>
        Choose any recorded meeting on the left to read its formatted recap and speaker transcript.
      </div>
      <div id="history-detail" style="display:none; flex-direction:column; gap:12px; flex:1; min-height:0;">
        <div class="panel-head" style="padding-bottom:10px; border-bottom:1px solid var(--border);">
          <div>
            <h2 id="history-detail-title" class="panel-title"></h2>
            <div id="history-detail-sub" class="panel-sub"></div>
          </div>
          <div class="btn-row">
            <div class="sub-tabs">
              <button id="hist-tab-summary" class="sub-tab active" onclick="setHistoryMode('summary')">Recap</button>
              <button id="hist-tab-notes" class="sub-tab" onclick="setHistoryMode('notes')">Transcript</button>
            </div>
            <button id="btn-copy-recap" class="sm" onclick="copyHistoryField('summary')">Copy Recap</button>
            <button id="btn-copy-notes" class="sm" onclick="copyHistoryField('notes')">Copy Transcript</button>
          </div>
        </div>
        <div id="history-detail-box" class="detail-body"></div>
      </div>
    </section>
  </div>
</main>

<!-- TAB 3: VOICES -->
<main id="view-voices" class="view">
  <div class="info-banner">
    Voiceprints run 100% locally on Mac Studio and are saved privately in <code>~/.config/freefall/voices.json</code>. Naming or merging a voice retroactively updates the current transcript and recognizes that person in future meetings.
  </div>
  <div class="voices-grid">
    <section class="panel">
      <div class="panel-head">
        <div>
          <h2 class="panel-title">Voices in This Meeting</h2>
          <div class="panel-sub">Name an unknown speaker or merge into someone already saved</div>
        </div>
      </div>
      <div id="voices-session-list" class="stack"></div>
    </section>

    <section class="panel">
      <div class="panel-head">
        <div>
          <h2 class="panel-title">Saved Voiceprints</h2>
          <div class="panel-sub">Recognized automatically across future meetings</div>
        </div>
        <button class="ghost sm" onclick="refreshSpeakers()">Refresh</button>
      </div>
      <div id="voices-enrolled-list" class="stack"></div>
    </section>
  </div>
</main>

<script>
const actionsMap = new Map();
const safetyLog = [];
const openPreviews = new Map();
const openEdits = new Set();
const partials = { me: "", room: "" };
let notesLines = [];
let latestSummary = "";
let sessionSpeakers = [];
let enrolledSpeakers = [];
let suggestedAttendees = [];
let customPeople = [];
let calendarState = { enabled: false, events: [], active: null };
let factChecks = [];
let coachMode = "off";
let latestCue = null;
let sessionsCache = [];
let currentSessionId = "";
let renameTarget = null;
let renameLine = null;
let selectedHistory = null;
let historyMode = "summary";
let activeTab = "live";
let toastTimer = null;

function esc(s) {
  return String(s == null ? "" : s)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function showToast(msg) {
  const el = document.getElementById("toast");
  if (!el) return;
  el.textContent = msg;
  el.style.display = "block";
  if (toastTimer) clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { el.style.display = "none"; }, 3800);
}

function speakerColorClass(name) {
  if (!name || name === "Me") return "me";
  if (name === "Room" || /^Speaker \d+$/i.test(name)) return "anon";
  let h = 0;
  for (let i = 0; i < name.length; i++) h = (h * 31 + name.charCodeAt(i)) >>> 0;
  return "sp-" + (h % 5);
}

function formatSessionTitle(id) {
  const m = /^(\d{4})-(\d{2})-(\d{2})-(\d{2})(\d{2})(?:-(\d+))?$/.exec(id || "");
  if (!m) return id || "Session";
  const dt = new Date(Number(m[1]), Number(m[2]) - 1, Number(m[3]), Number(m[4]), Number(m[5]));
  const now = new Date();
  const sameDay = (a, b) => a.getFullYear() === b.getFullYear() && a.getMonth() === b.getMonth() && a.getDate() === b.getDate();
  const yesterday = new Date(now.getFullYear(), now.getMonth(), now.getDate() - 1);
  const timeStr = dt.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
  const suffix = m[6] ? ` (#${m[6]})` : "";
  if (sameDay(dt, now)) return `Today, ${timeStr}${suffix}`;
  if (sameDay(dt, yesterday)) return `Yesterday, ${timeStr}${suffix}`;
  const dateStr = dt.toLocaleDateString([], { month: "short", day: "numeric" });
  return `${dateStr}, ${timeStr}${suffix}`;
}

/* XSS-safe Markdown Renderer */
function renderInlineMd(raw) {
  let s = esc(raw);
  // Inline code first (protect its contents with placeholders)
  const codes = [];
  s = s.replace(/`([^`]+)`/g, (_, inner) => {
    codes.push(`<code>${inner}</code>`);
    return `\u0000CODE${codes.length - 1}\u0000`;
  });
  // Markdown links [label](https://...)
  s = s.replace(/\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g, '<a href="$2" target="_blank" rel="noopener">$1</a>');
  // Bare URLs (not already inside href="...")
  s = s.replace(/(^|[\s(])(https?:\/\/[^\s<)]+)/g, '$1<a href="$2" target="_blank" rel="noopener">$2</a>');
  // Bold and italic
  s = s.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
  s = s.replace(/__([^_]+)__/g, "<strong>$1</strong>");
  s = s.replace(/(^|[^*])\*([^*]+)\*(?!\*)/g, "$1<em>$2</em>");
  // Restore code spans
  s = s.replace(/\u0000CODE(\d+)\u0000/g, (_, i) => codes[Number(i)]);
  return s;
}

function renderMarkdown(md) {
  const src = String(md || "").replace(/\r\n/g, "\n").trim();
  if (!src) return '<div class="empty-state">No recap written yet.</div>';
  const lines = src.split("\n");
  const out = [];
  let inUl = false;
  let inOl = false;
  let inCode = false;
  let codeBuf = [];

  const closeLists = () => {
    if (inUl) { out.push("</ul>"); inUl = false; }
    if (inOl) { out.push("</ol>"); inOl = false; }
  };

  for (const rawLine of lines) {
    if (rawLine.trim().startsWith("```")) {
      closeLists();
      if (!inCode) {
        inCode = true;
        codeBuf = [];
      } else {
        out.push(`<pre><code>${esc(codeBuf.join("\n"))}</code></pre>`);
        inCode = false;
        codeBuf = [];
      }
      continue;
    }
    if (inCode) {
      codeBuf.push(rawLine);
      continue;
    }

    const trimmed = rawLine.trim();
    if (!trimmed) {
      closeLists();
      continue;
    }
    if (/^---+$/.test(trimmed) || /^\*\*\*+$/.test(trimmed)) {
      closeLists();
      out.push("<hr>");
      continue;
    }
    const hm = /^(#{1,3})\s+(.+)$/.exec(trimmed);
    if (hm) {
      closeLists();
      const lvl = hm[1].length;
      out.push(`<h${lvl}>${renderInlineMd(hm[2])}</h${lvl}>`);
      continue;
    }
    const bq = /^>\s?(.*)$/.exec(trimmed);
    if (bq) {
      closeLists();
      out.push(`<blockquote>${renderInlineMd(bq[1])}</blockquote>`);
      continue;
    }
    const ul = /^[-*•]\s+(.+)$/.exec(trimmed);
    if (ul) {
      if (inOl) { out.push("</ol>"); inOl = false; }
      if (!inUl) { out.push("<ul>"); inUl = true; }
      out.push(`<li>${renderInlineMd(ul[1])}</li>`);
      continue;
    }
    const ol = /^\d+[.)]\s+(.+)$/.exec(trimmed);
    if (ol) {
      if (inUl) { out.push("</ul>"); inUl = false; }
      if (!inOl) { out.push("<ol>"); inOl = true; }
      out.push(`<li>${renderInlineMd(ol[1])}</li>`);
      continue;
    }
    closeLists();
    out.push(`<p>${renderInlineMd(trimmed)}</p>`);
  }
  if (inCode) {
    out.push(`<pre><code>${esc(codeBuf.join("\n"))}</code></pre>`);
  }
  closeLists();
  return out.join("");
}

function linkifyOutput(text) {
  return renderInlineMd(text);
}

/* Friendly Transcript Line Renderer */
function renderTranscriptHTML(lines, { clickableSpeakers = false, filterText = "" } = {}) {
  const q = (filterText || "").trim().toLowerCase();
  const rows = [];
  for (const raw of lines) {
    const line = String(raw || "").trim();
    if (!line || line.startsWith("# Meeting")) continue;
    if (q && !line.toLowerCase().includes(q)) continue;

    if (line.startsWith("---") || line.toLowerCase().startsWith("_meeting ended") || line.toLowerCase().startsWith("meeting ended")) {
      rows.push(`<div class="utt-divider">${esc(line.replace(/^_+|_+$/g, ""))}</div>`);
      continue;
    }

    const m = /^\[([^\]]+)\]\s+([^:]+):\s*(.*)$/.exec(line);
    if (m) {
      const ts = m[1];
      const speaker = m[2].trim();
      const text = m[3];
      if (speaker.toLowerCase().startsWith("action #")) {
        rows.push(`<div class="utt-action"><strong>${esc(speaker)}</strong>: ${esc(text)} <span class="utt-time" style="margin-left:6px">${esc(ts)}</span></div>`);
        continue;
      }
      const isMe = speaker === "Me";
      const cls = speakerColorClass(speaker);
      const chip = clickableSpeakers
        ? `<button type="button" class="speaker-chip ${cls} clickable" title="Click to tag who spoke here" onclick="startTagLine('${esc(speaker)}', '${esc(line)}')">${esc(speaker)}</button>`
        : `<span class="speaker-chip ${cls}">${esc(speaker)}</span>`;
      rows.push(`<div class="utt ${isMe ? "is-me" : ""}">
        <div class="utt-head">${chip}<span class="utt-time">${esc(ts)}</span></div>
        <div class="utt-body">${esc(text)}</div>
      </div>`);
      continue;
    }

    rows.push(`<div class="utt-action">${esc(line)}</div>`);
  }
  return rows.join("");
}

/* Navigation */
function switchTab(tab) {
  activeTab = tab;
  for (const name of ["live", "history", "voices"]) {
    document.getElementById(`view-${name}`).classList.toggle("active", name === tab);
    document.getElementById(`tab-${name}`).classList.toggle("active", name === tab);
  }
  if (tab === "history") loadSessionsList();
  if (tab === "voices") refreshSpeakers();
}

window.addEventListener("hashchange", () => {
  if (window.location.hash === "#history") switchTab("history");
  else if (window.location.hash === "#voices") switchTab("voices");
  else switchTab("live");
});

/* Live Transcript & Partials */
function renderPartial() {
  const el = document.getElementById("live-partial");
  const lines = [];
  if (partials.me) lines.push(partials.me);
  if (partials.room) lines.push(partials.room);
  if (!lines.length) {
    el.style.display = "none";
    el.textContent = "";
  } else {
    el.style.display = "block";
    el.textContent = lines.join("\n");
  }
}

function renderNotes() {
  const box = document.getElementById("notes-box");
  const filter = (document.getElementById("live-filter") || {}).value || "";
  const html = renderTranscriptHTML(notesLines.slice(-250), { clickableSpeakers: true, filterText: filter });
  if (!html) {
    box.innerHTML = filter
      ? '<div class="empty-state"><strong>No matching lines</strong>Try clearing your filter.</div>'
      : '<div class="empty-state"><strong>Waiting for speech</strong>Speak naturally or say "Freefall, ..." anytime to queue a draft.</div>';
  } else {
    box.innerHTML = html;
    if (!filter) box.scrollTop = box.scrollHeight;
  }
}

/* Actions & Approvals */
function stateClass(st) {
  if (st === "done" || st === "approved") return "pill-ok";
  if (st === "failed" || st === "rejected") return "pill-err";
  if (st === "running") return "pill-accent";
  return "pill-warn";
}

function stateLabel(st) {
  if (st === "draft_ready") return "Draft Ready";
  if (st === "proposed") return "Needs Approval";
  return st ? st.charAt(0).toUpperCase() + st.slice(1) : "";
}

function renderActions() {
  const el = document.getElementById("actions-list");
  const items = Array.from(actionsMap.values()).sort((a, b) => b.id - a.id);
  const waitingCount = items.filter(a => a.state === "proposed" || a.state === "draft_ready").length;
  const badge = document.getElementById("badge-actions");
  if (waitingCount > 0) {
    badge.style.display = "inline-block";
    badge.textContent = String(waitingCount);
    badge.className = "tab-count alert";
  } else {
    badge.style.display = "none";
  }

  if (!items.length) {
    el.innerHTML = '<div class="empty-state"><strong>No actions yet</strong>Jira tickets, follow-up emails, and tasks extracted from the meeting appear here for your approval.</div>';
    return;
  }

  el.innerHTML = items.map(a => {
    const waiting = a.state === "proposed" || a.state === "draft_ready";
    const safety = a.safety_verdict && a.safety_verdict !== "allow"
      ? `<span class="pill ${a.safety_verdict === "refuse" ? "pill-err" : "pill-warn"}">safety: ${esc(a.safety_verdict)}</span>`
      : "";
    const err = a.error ? `<div class="card-meta" style="color:var(--warn)">${esc(a.error)}</div>` : "";
    const out = a.output ? `<div class="card-meta" style="color:var(--ok)">${linkifyOutput(a.output)}</div>` : "";
    const hasPreview = Boolean(a.draft_path || a.log_path);
    const previewText = openPreviews.get(a.id);
    const previewHtml = previewText != null ? `<div class="preview-box">${esc(previewText)}</div>` : "";
    const editing = waiting && openEdits.has(a.id);
    const editHtml = editing
      ? `<div class="edit-form">
           <input id="edit-title-${a.id}" type="text" value="${esc(a.title)}" placeholder="Title">
           ${a.kind === "email" ? `<input id="edit-to-${a.id}" type="text" value="${esc((a.to || []).join(", "))}" placeholder="To (comma-separated emails)">` : ""}
           <textarea id="edit-details-${a.id}" placeholder="Details">${esc(a.details || "")}</textarea>
           <div class="btn-row">
             <button class="approve sm" onclick="saveEdit(${a.id}, '${esc(a.kind)}')">Save Changes</button>
             <button class="sm" onclick="toggleEdit(${a.id})">Cancel</button>
           </div>
         </div>`
      : "";
    const btns = `<div class="btn-row">
      ${waiting ? `<button class="approve sm" onclick="act(${a.id}, 'approve')">Approve</button>` : ""}
      ${waiting ? `<button class="reject sm" onclick="act(${a.id}, 'reject')">Reject</button>` : ""}
      ${waiting ? `<button class="sm" onclick="toggleEdit(${a.id})">${editing ? "Close Edit" : "Edit"}</button>` : ""}
      ${hasPreview ? `<button class="sm" onclick="togglePreview(${a.id}, ${Boolean(a.draft_path)})">${previewText != null ? "Hide Preview" : (a.draft_path ? "Preview Draft" : "View Log")}</button>` : ""}
      ${a.draft_path ? `<button class="sm" onclick="copyDraft(${a.id})">Copy Draft</button>` : ""}
    </div>`;
    return `<div class="card">
      <div class="card-head">
        <span class="card-title">#${a.id} ${esc(a.title)}</span>
        <div class="btn-row">
          <span class="pill">${esc(a.kind)}</span>
          <span class="pill ${stateClass(a.state)}">${esc(stateLabel(a.state))}</span>
          ${safety}
        </div>
      </div>
      ${a.details ? `<div class="md" style="font-size:13px">${renderMarkdown(a.details)}</div>` : ""}
      ${out}
      ${err}
      ${btns}
      ${editHtml}
      ${previewHtml}
    </div>`;
  }).join("");
}

function renderSafety() {
  const countEl = document.getElementById("safety-count");
  const listEl = document.getElementById("safety-list");
  countEl.textContent = String(safetyLog.length);
  if (!safetyLog.length) {
    listEl.innerHTML = '<div class="card-meta">No safety flags in this session.</div>';
    return;
  }
  const hasRefusal = safetyLog.some(ev => ev.verdict === "refuse");
  countEl.className = hasRefusal ? "pill pill-warn" : "pill";
  listEl.innerHTML = safetyLog.slice(-10).reverse().map(ev =>
    `<div class="card" style="padding:9px 11px;">
       <div class="card-head">
         <span class="card-meta">${ev.action_id != null ? "#" + esc(ev.action_id) + " " : ""}${esc(ev.title)}</span>
         <span class="pill ${ev.verdict === "allow" ? "pill-ok" : (ev.verdict === "refuse" ? "pill-err" : "pill-warn")}">${esc(ev.verdict)}</span>
       </div>
       <div class="card-meta">${esc(ev.reason)}</div>
     </div>`
  ).join("");
}

async function act(id, op) {
  openEdits.delete(id);
  const res = await fetch(`/actions/${id}/${op}`, {
    method: "POST",
    headers: { "X-Freefall-Panel": "1" },
    credentials: "same-origin"
  });
  if (res.ok) {
    const data = await res.json();
    if (data.action) {
      actionsMap.set(id, data.action);
      renderActions();
    }
    if (data.note) showToast(data.note);
  } else {
    const err = await res.json().catch(() => ({}));
    showToast(err.error || `Action failed (HTTP ${res.status})`);
  }
}

async function copyText(text, label) {
  if (!text) return;
  try {
    await navigator.clipboard.writeText(text);
    showToast(label);
  } catch {
    const ta = document.createElement("textarea");
    ta.value = text;
    document.body.appendChild(ta);
    ta.select();
    document.execCommand("copy");
    document.body.removeChild(ta);
    showToast(label);
  }
}

async function copyDraft(id) {
  const res = await fetch(`/actions/${id}/draft`, { credentials: "same-origin" });
  if (res.ok) await copyText(await res.text(), `Copied draft #${id} to clipboard.`);
}

function toggleEdit(id) {
  if (openEdits.has(id)) openEdits.delete(id);
  else openEdits.add(id);
  renderActions();
}

async function saveEdit(id, kind) {
  const titleEl = document.getElementById(`edit-title-${id}`);
  const detailsEl = document.getElementById(`edit-details-${id}`);
  const body = { title: titleEl ? titleEl.value : "", details: detailsEl ? detailsEl.value : "" };
  if (kind === "email") {
    const toEl = document.getElementById(`edit-to-${id}`);
    body.to = toEl ? toEl.value.split(",").map(s => s.trim()).filter(Boolean) : [];
  }
  const res = await fetch(`/actions/${id}/edit`, {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-Freefall-Panel": "1" },
    credentials: "same-origin",
    body: JSON.stringify(body)
  });
  if (res.ok) {
    openEdits.delete(id);
    openPreviews.delete(id);
    const data = await res.json();
    if (data.action) actionsMap.set(id, data.action);
    renderActions();
    showToast(`Saved edits to action #${id}.`);
  }
}

async function togglePreview(id, hasDraft) {
  if (openPreviews.has(id)) {
    openPreviews.delete(id);
    renderActions();
    return;
  }
  const url = hasDraft ? `/actions/${id}/draft` : `/actions/${id}/log`;
  const res = await fetch(url, { credentials: "same-origin" });
  openPreviews.set(id, res.ok ? await res.text() : `Preview unavailable (HTTP ${res.status})`);
  renderActions();
}

/* Live Recap */
async function generateSummary() {
  switchTab("live");
  const sec = document.getElementById("summary-section");
  const box = document.getElementById("summary-box");
  sec.style.display = "flex";
  box.innerHTML = '<div class="card-meta">Generating meeting recap...</div>';
  const res = await fetch("/summary", {
    method: "POST",
    headers: { "X-Freefall-Panel": "1" },
    credentials: "same-origin"
  });
  if (res.ok) {
    const data = await res.json();
    latestSummary = data.summary || "";
    box.innerHTML = renderMarkdown(latestSummary);
  } else {
    box.innerHTML = `<div class="card-meta" style="color:var(--err)">Recap failed (HTTP ${res.status})</div>`;
  }
}

async function copySummary() {
  await copyText(latestSummary, "Meeting recap copied to clipboard.");
}

/* Speakers & Voices Management */
function renderSpeakers() {
  const bar = document.getElementById("speakers-bar");
  const badge = document.getElementById("badge-voices");
  if (enrolledSpeakers.length > 0) {
    badge.style.display = "inline-block";
    badge.textContent = String(enrolledSpeakers.length);
  } else {
    badge.style.display = "none";
  }

  if (!sessionSpeakers.length) {
    bar.style.display = "none";
  } else {
    bar.style.display = "flex";
    bar.innerHTML = '<span class="card-meta">Voices heard:</span>' + sessionSpeakers.map(sp => {
      const cls = speakerColorClass(sp.name);
      return `<button type="button" class="speaker-chip ${cls} clickable" onclick="startRename('${esc(sp.name)}')">${esc(sp.name)}</button>`;
    }).join("");
  }

  renderPeopleBar();
  renderVoicesTab();
}

function renderVoicesTab() {
  const sessEl = document.getElementById("voices-session-list");
  const enrEl = document.getElementById("voices-enrolled-list");

  if (!sessionSpeakers.length) {
    sessEl.innerHTML = '<div class="empty-state"><strong>No Room voices heard yet</strong>When other people speak in a meeting, they appear here as Speaker 1, Speaker 2, or by their saved name.</div>';
  } else {
    sessEl.innerHTML = sessionSpeakers.map((sp, idx) => {
      const cls = speakerColorClass(sp.name);
      const mergeTargets = enrolledSpeakers.filter(e => e.name !== sp.name);
      const mergeSelect = mergeTargets.length
        ? `<select id="sess-merge-${idx}">
             <option value="">Merge into saved voice...</option>
             ${mergeTargets.map(m => `<option value="${esc(m.name)}">${esc(m.name)}</option>`).join("")}
           </select>`
        : "";
      return `<div class="voice-card">
        <div class="card-head">
          <span class="speaker-chip ${cls}">${esc(sp.name)}</span>
          <span class="pill ${sp.enrolled ? "pill-ok" : "pill-accent"}">${sp.enrolled ? "Saved" : "Unlabeled"}</span>
        </div>
        <div class="voice-controls">
          <input id="sess-name-${idx}" type="text" value="${sp.name.startsWith("Speaker ") ? "" : esc(sp.name)}" placeholder="Name (e.g. Linda)">
          ${mergeSelect}
          <button class="approve sm" onclick="saveVoiceFromCard('${esc(sp.name)}', 'sess-name-${idx}', 'sess-merge-${idx}')">Save</button>
        </div>
      </div>`;
    }).join("");
  }

  if (!enrolledSpeakers.length) {
    enrEl.innerHTML = '<div class="empty-state"><strong>No saved voiceprints yet</strong>Click any Speaker pill during a call to save their voiceprint locally.</div>';
  } else {
    enrEl.innerHTML = enrolledSpeakers.map((sp, idx) => {
      const cls = speakerColorClass(sp.name);
      const mergeTargets = enrolledSpeakers.filter(e => e.name !== sp.name);
      const mergeSelect = mergeTargets.length
        ? `<select id="enr-merge-${idx}">
             <option value="">Merge into...</option>
             ${mergeTargets.map(m => `<option value="${esc(m.name)}">${esc(m.name)}</option>`).join("")}
           </select>`
        : "";
      return `<div class="voice-card">
        <div class="card-head">
          <span class="speaker-chip ${cls}">${esc(sp.name)}</span>
          <span class="card-meta">${sp.count || 1} sample${(sp.count || 1) === 1 ? "" : "s"}</span>
        </div>
        <div class="voice-controls">
          <input id="enr-name-${idx}" type="text" value="${esc(sp.name)}" placeholder="New name">
          ${mergeSelect}
          <button class="sm" onclick="saveVoiceFromCard('${esc(sp.name)}', 'enr-name-${idx}', 'enr-merge-${idx}')">Update</button>
          <button class="reject sm" onclick="forgetVoice('${esc(sp.name)}')">Forget</button>
        </div>
      </div>`;
    }).join("");
  }
}

function allPeopleOptions() {
  const set = new Set(["Me"]);
  for (const n of customPeople) set.add(n);
  for (const n of suggestedAttendees) set.add(n);
  for (const e of enrolledSpeakers) set.add(e.name);
  return Array.from(set);
}

function addMeetingPerson() {
  const inp = document.getElementById("add-person-input");
  const name = (inp.value || "").trim();
  if (!name) return;
  if (!customPeople.includes(name)) customPeople.push(name);
  inp.value = "";
  renderPeopleBar();
  if (renameTarget || renameLine) renderRenameSuggestions();
}

function renderPeopleBar() {
  const el = document.getElementById("people-chips");
  if (!el) return;
  const people = allPeopleOptions().filter(n => n !== "Me");
  el.innerHTML = people.slice(0, 10).map(name => {
    const cls = speakerColorClass(name);
    return `<button type="button" class="speaker-chip ${cls} clickable" title="Click to tag the latest line as ${esc(name)}" onclick="tagLatestAs('${esc(name)}')">${esc(name)}</button>`;
  }).join("");
}

function tagLatestAs(name) {
  if (renameLine) {
    quickPickSpeakerName(name);
    return;
  }
  for (let i = notesLines.length - 1; i >= 0; i--) {
    const ln = String(notesLines[i] || "").trim();
    if (/^\[[^\]]+\]\s+[^:]+:\s*/.test(ln) && !ln.includes("ACTION #") && !ln.toLowerCase().includes("meeting ended")) {
      renameLine = ln;
      renameTarget = null;
      quickPickSpeakerName(name);
      return;
    }
  }
  showToast(`Added "${name}". Click any line's speaker badge to tag them.`);
}

function renderRenameSuggestions() {
  const sugRow = document.getElementById("rename-suggestions");
  if (!sugRow) return;
  const opts = allPeopleOptions().filter(n => n !== renameTarget);
  if (opts.length) {
    sugRow.style.display = "flex";
    sugRow.innerHTML = '<span class="card-meta">Quick tag:</span>' + opts.slice(0, 10).map(name =>
      `<button type="button" class="sm" onclick="quickPickSpeakerName('${esc(name)}')">${esc(name)}</button>`
    ).join("");
  } else {
    sugRow.style.display = "none";
  }
}

function startTagLine(speaker, fullLine) {
  renameTarget = speaker;
  renameLine = fullLine;
  document.getElementById("rename-prompt").textContent = `Tag speaker (currently "${speaker}"):`;
  const inp = document.getElementById("rename-input");
  inp.value = (speaker === "Me" || speaker.startsWith("Speaker ")) ? "" : speaker;
  const sel = document.getElementById("rename-merge-select");
  const mergeTargets = enrolledSpeakers.filter(e => e.name !== speaker);
  if (mergeTargets.length) {
    sel.style.display = "inline-block";
    sel.innerHTML = '<option value="">Or saved voice...</option>' + mergeTargets.map(m => `<option value="${esc(m.name)}">${esc(m.name)}</option>`).join("");
  } else {
    sel.style.display = "none";
  }
  document.getElementById("btn-save-line").style.display = "inline-flex";
  document.getElementById("btn-save-all").style.display = speaker === "Me" ? "none" : "inline-flex";
  renderRenameSuggestions();
  document.getElementById("rename-row").style.display = "flex";
  inp.focus();
}

function startRename(label) {
  renameTarget = label;
  renameLine = null;
  document.getElementById("rename-prompt").textContent = `Rename all "${label}":`;
  const inp = document.getElementById("rename-input");
  inp.value = label.startsWith("Speaker ") ? "" : label;
  const sel = document.getElementById("rename-merge-select");
  const mergeTargets = enrolledSpeakers.filter(e => e.name !== label);
  if (mergeTargets.length) {
    sel.style.display = "inline-block";
    sel.innerHTML = '<option value="">Or merge into...</option>' + mergeTargets.map(m => `<option value="${esc(m.name)}">${esc(m.name)}</option>`).join("");
  } else {
    sel.style.display = "none";
  }
  document.getElementById("btn-save-line").style.display = "none";
  document.getElementById("btn-save-all").style.display = "inline-flex";
  renderRenameSuggestions();
  document.getElementById("rename-row").style.display = "flex";
  inp.focus();
}

function quickPickSpeakerName(name) {
  document.getElementById("rename-input").value = name;
  submitRename(renameLine ? "line" : "all");
}

function onMergePick() {
  const sel = document.getElementById("rename-merge-select");
  if (sel && sel.value) {
    document.getElementById("rename-input").value = sel.value;
  }
}

function cancelRename() {
  renameTarget = null;
  renameLine = null;
  document.getElementById("rename-row").style.display = "none";
}

async function submitRename(scope) {
  const newName = (document.getElementById("rename-input").value || "").trim();
  if (!newName) return;
  if (!customPeople.includes(newName) && newName !== "Me") customPeople.push(newName);
  const mode = scope || (renameLine ? "line" : "all");
  if (mode === "line" && renameLine) {
    const res = await fetch("/notes/tag-line", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Freefall-Panel": "1" },
      credentials: "same-origin",
      body: JSON.stringify({ line: renameLine, speaker: newName, remember_voice: true })
    });
    if (res.ok) {
      const data = await res.json();
      sessionSpeakers = data.session || sessionSpeakers;
      enrolledSpeakers = data.enrolled || enrolledSpeakers;
      renderSpeakers();
      renderPeopleBar();
      showToast(data.persisted ? `Tagged "${newName}" & learned their voiceprint.` : `Tagged line as "${newName}".`);
      cancelRename();
      await refreshNotes();
    } else {
      const err = await res.json().catch(() => ({}));
      showToast(err.error || "Could not tag line.");
    }
    return;
  }
  if (!renameTarget) return;
  const ok = await renameOrMergeSpeaker(renameTarget, newName);
  if (ok) cancelRename();
}

async function saveVoiceFromCard(oldName, inputId, selectId) {
  const sel = document.getElementById(selectId);
  const inp = document.getElementById(inputId);
  const target = (sel && sel.value) ? sel.value.trim() : ((inp && inp.value) ? inp.value.trim() : "");
  if (!target || target === oldName) return;
  await renameOrMergeSpeaker(oldName, target);
}

async function renameOrMergeSpeaker(fromName, toName) {
  const res = await fetch("/speakers/rename", {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-Freefall-Panel": "1" },
    credentials: "same-origin",
    body: JSON.stringify({ from: fromName, to: toName })
  });
  if (res.ok) {
    const data = await res.json();
    sessionSpeakers = data.session || sessionSpeakers;
    enrolledSpeakers = data.enrolled || enrolledSpeakers;
    renderSpeakers();
    showToast(`Saved "${toName}" and updated transcript.`);
    await refreshNotes();
    return true;
  }
  const err = await res.json().catch(() => ({}));
  showToast(err.error || "Could not update speaker.");
  return false;
}

async function forgetVoice(name) {
  const res = await fetch("/speakers/forget", {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-Freefall-Panel": "1" },
    credentials: "same-origin",
    body: JSON.stringify({ name })
  });
  if (res.ok) {
    const data = await res.json();
    sessionSpeakers = data.session || sessionSpeakers;
    enrolledSpeakers = data.enrolled || enrolledSpeakers;
    renderSpeakers();
    showToast(`Forgot saved voiceprint "${name}".`);
  } else {
    showToast("Could not forget voiceprint.");
  }
}

async function refreshSpeakers() {
  const res = await fetch("/speakers", { credentials: "same-origin" });
  if (res.ok) {
    const data = await res.json();
    sessionSpeakers = data.session || [];
    enrolledSpeakers = data.enrolled || [];
    renderSpeakers();
  }
}

async function refreshNotes() {
  const res = await fetch("/notes", { credentials: "same-origin" });
  if (res.ok) {
    const data = await res.json();
    notesLines = data.lines || [];
    renderNotes();
  }
}

/* Fact Checks, Coach & Outlook Calendar */
function verdictClass(v) {
  if (v === "verified") return "pill-ok";
  if (v === "correction") return "pill-err";
  return "pill-warn";
}

function verdictLabel(v) {
  if (v === "correction") return "Correction";
  if (v === "contradiction") return "Contradiction";
  if (v === "caveat") return "Caveat";
  if (v === "verified") return "Verified";
  return v || "";
}

function renderFactChecks() {
  const countEl = document.getElementById("factcheck-count");
  const listEl = document.getElementById("factcheck-list");
  if (!listEl) return;
  countEl.textContent = String(factChecks.length);
  if (!factChecks.length) {
    listEl.innerHTML = '<div class="card-meta">Listening for concrete claims to verify...</div>';
    return;
  }
  listEl.innerHTML = factChecks.slice(0, 8).map(fc => `
    <div class="card" style="padding:10px 12px;">
      <div class="card-head">
        <span class="card-meta" style="font-weight:600; color:var(--text-soft);">${esc(fc.speaker)}: "${esc(fc.claim)}"</span>
        <span class="pill ${verdictClass(fc.verdict)}">${esc(verdictLabel(fc.verdict))}</span>
      </div>
      <div class="md" style="font-size:13px">${renderMarkdown(fc.check)}</div>
      ${fc.whisper ? `<div class="card-meta" style="color:#93c5fd;">Say: "${esc(fc.whisper)}"</div>` : ""}
    </div>
  `).join("");
}

function renderCoach() {
  const sel = document.getElementById("coach-mode-select");
  if (sel) sel.value = coachMode || "off";
  const el = document.getElementById("latest-cue");
  if (!el) return;
  if (latestCue && latestCue.text) {
    el.style.display = "block";
    el.innerHTML = `<strong>Whisper (${esc(latestCue.mode || "coach")}):</strong> ${esc(latestCue.text)}`;
  } else {
    el.style.display = "none";
  }
}

async function setCoachMode(mode) {
  const res = await fetch("/coach/mode", {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-Freefall-Panel": "1" },
    credentials: "same-origin",
    body: JSON.stringify({ mode })
  });
  if (res.ok) {
    const data = await res.json();
    coachMode = data.mode || mode;
    renderCoach();
    showToast(coachMode === "off" ? "Earbuds coach muted." : `Earbuds coach set to "${coachMode}".`);
  }
}

async function nudgeCoach() {
  showToast("Thinking of a line...");
  const res = await fetch("/coach/nudge", {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-Freefall-Panel": "1" },
    credentials: "same-origin",
    body: JSON.stringify({})
  });
  if (res.ok) {
    const data = await res.json();
    if (data.cue) {
      latestCue = data.cue;
      renderCoach();
    } else {
      showToast("Need a little more conversation first.");
    }
  }
}

function formatEventTime(iso) {
  if (!iso) return "";
  const dt = new Date(iso);
  if (Number.isNaN(dt.getTime())) return "";
  return dt.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
}

function renderCalendar() {
  const strip = document.getElementById("calendar-strip");
  if (!strip) return;
  const events = (calendarState && calendarState.events) || [];
  if (!calendarState.enabled || !events.length) {
    strip.style.display = "none";
    return;
  }
  strip.style.display = "flex";
  const featured = calendarState.active || events[0];
  const badge = document.getElementById("cal-badge");
  const titleEl = document.getElementById("cal-title");
  const metaEl = document.getElementById("cal-meta");
  const joinEl = document.getElementById("cal-join");

  if (featured.is_now) {
    badge.textContent = "Now";
    badge.className = "pill pill-ok";
  } else if (featured.minutes_until <= 15 && featured.minutes_until >= 0) {
    badge.textContent = `In ${featured.minutes_until}m`;
    badge.className = "pill pill-warn";
  } else {
    badge.textContent = formatEventTime(featured.start) || "Up Next";
    badge.className = "pill pill-accent";
  }
  titleEl.textContent = featured.title || "Upcoming Meeting";
  const attCount = featured.attendee_count || (featured.attendees || []).length;
  const timeRange = [formatEventTime(featured.start), formatEventTime(featured.end)].filter(Boolean).join(" - ");
  metaEl.textContent = [timeRange, attCount ? `${attCount} people` : ""].filter(Boolean).join(" • ");

  if (featured.conference_url) {
    joinEl.href = featured.conference_url;
    joinEl.style.display = "inline-flex";
  } else {
    joinEl.style.display = "none";
  }

  const drawer = document.getElementById("cal-drawer");
  drawer.innerHTML = events.slice(0, 8).map(ev => {
    const isActive = calendarState.active && calendarState.active.id === ev.id;
    const names = (ev.attendees || []).slice(0, 4).map(a => a.name).join(", ");
    return `<div class="cal-row">
      <div>
        <div style="font-weight:600; font-size:13px;">${esc(ev.title)} ${isActive ? '<span class="pill pill-ok" style="margin-left:6px">Active Context</span>' : ""}</div>
        <div class="card-meta">${esc(formatEventTime(ev.start))} - ${esc(formatEventTime(ev.end))}${names ? " • " + esc(names) : ""}</div>
      </div>
      <div class="btn-row">
        ${ev.conference_url ? `<a href="${esc(ev.conference_url)}" target="_blank" rel="noopener" style="text-decoration:none;"><button class="sm" type="button">Join</button></a>` : ""}
        ${!isActive ? `<button class="sm" type="button" onclick="bindCalendarEvent('${esc(ev.id)}')">Use as Context</button>` : ""}
      </div>
    </div>`;
  }).join("");
}

function toggleCalendarDrawer() {
  const drawer = document.getElementById("cal-drawer");
  drawer.style.display = drawer.style.display === "flex" ? "none" : "flex";
}

async function bindCalendarEvent(eventId) {
  const res = await fetch("/calendar/active", {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-Freefall-Panel": "1" },
    credentials: "same-origin",
    body: JSON.stringify({ event_id: eventId })
  });
  if (res.ok) {
    calendarState = await res.json();
    suggestedAttendees = (calendarState.active && calendarState.active.attendees)
      ? calendarState.active.attendees.map(a => a.name)
      : [];
    renderCalendar();
    const lbl = document.getElementById("session-label");
    if (lbl && calendarState.active) lbl.textContent = `${calendarState.active.title} • ${formatSessionTitle(currentSessionId)}`;
    showToast("Linked Outlook meeting & attendees.");
  }
}

/* Past Meetings Browser */
async function loadSessionsList() {
  const res = await fetch("/sessions", { credentials: "same-origin" });
  if (!res.ok) {
    document.getElementById("history-list").innerHTML = '<div class="empty-state">Could not load meetings.</div>';
    return;
  }
  const data = await res.json();
  sessionsCache = data.sessions || [];
  const badge = document.getElementById("badge-sessions");
  const recordedCount = sessionsCache.filter(s => s.line_count > 0 || s.has_summary).length;
  if (recordedCount > 0) {
    badge.style.display = "inline-block";
    badge.textContent = String(recordedCount);
  }
  renderSessionsList();

  if (!selectedHistory && sessionsCache.length) {
    const preferred = sessionsCache.find(s => s.has_summary || s.line_count > 0) || sessionsCache[0];
    if (preferred) loadHistorySession(preferred.id);
  }
}

function renderSessionsList() {
  const listEl = document.getElementById("history-list");
  const q = ((document.getElementById("history-filter") || {}).value || "").trim().toLowerCase();
  const filtered = sessionsCache.filter(s => {
    if (!q) return true;
    return s.id.toLowerCase().includes(q)
      || formatSessionTitle(s.id).toLowerCase().includes(q)
      || (s.preview || "").toLowerCase().includes(q);
  });
  if (!filtered.length) {
    listEl.innerHTML = '<div class="empty-state"><strong>No meetings found</strong>Start a meeting to record transcripts and recaps.</div>';
    return;
  }
  listEl.innerHTML = filtered.map(s => {
    const selected = selectedHistory && selectedHistory.id === s.id;
    const pills = [];
    if (s.current) pills.push('<span class="pill pill-ok">Current</span>');
    if (s.has_summary) pills.push('<span class="pill pill-accent">Recap</span>');
    if (s.action_count > 0) pills.push(`<span class="pill">${s.action_count} action${s.action_count === 1 ? "" : "s"}</span>`);
    if (s.line_count > 0) pills.push(`<span class="card-meta">${s.line_count} line${s.line_count === 1 ? "" : "s"}</span>`);
    return `<button type="button" class="session-item ${selected ? "selected" : ""}" onclick="loadHistorySession('${esc(s.id)}')">
      <span class="session-date">${esc(s.title || formatSessionTitle(s.id))}</span>
      ${s.title ? `<span class="card-meta">${esc(formatSessionTitle(s.id))}</span>` : ""}
      ${s.preview ? `<span class="session-preview">${esc(s.preview)}</span>` : '<span class="session-preview">Empty session</span>'}
      <span class="session-meta">${pills.join("")}</span>
    </button>`;
  }).join("");
}

async function loadHistorySession(id) {
  const res = await fetch(`/sessions/${encodeURIComponent(id)}`, { credentials: "same-origin" });
  if (!res.ok) return;
  selectedHistory = await res.json();
  historyMode = selectedHistory.summary ? "summary" : "notes";
  document.getElementById("history-empty").style.display = "none";
  document.getElementById("history-detail").style.display = "flex";
  document.getElementById("history-detail-title").textContent = selectedHistory.title || formatSessionTitle(selectedHistory.id);
  document.getElementById("history-detail-sub").textContent =
    (selectedHistory.title ? formatSessionTitle(selectedHistory.id) + " • " : "") +
    selectedHistory.id +
    (selectedHistory.current ? " (Active session)" : "");
  document.getElementById("btn-copy-recap").style.display = selectedHistory.summary ? "inline-flex" : "none";
  renderSessionsList();
  renderHistoryDetail();
}

function setHistoryMode(mode) {
  historyMode = mode;
  renderHistoryDetail();
}

function renderHistoryDetail() {
  if (!selectedHistory) return;
  document.getElementById("hist-tab-summary").classList.toggle("active", historyMode === "summary");
  document.getElementById("hist-tab-notes").classList.toggle("active", historyMode === "notes");
  const box = document.getElementById("history-detail-box");
  if (historyMode === "summary") {
    if (selectedHistory.summary) {
      box.innerHTML = `<div class="md">${renderMarkdown(selectedHistory.summary)}</div>`;
    } else {
      box.innerHTML = '<div class="empty-state"><strong>No recap saved for this meeting</strong>Switch to Transcript to read the full conversation.</div>';
    }
  } else {
    const lines = String(selectedHistory.notes || "").split("\n");
    const html = renderTranscriptHTML(lines, { clickableSpeakers: false });
    box.innerHTML = html
      ? `<div class="stack">${html}</div>`
      : '<div class="empty-state"><strong>No transcript lines</strong>Nothing was spoken in this session.</div>';
  }
}

async function copyHistoryField(field) {
  if (!selectedHistory) return;
  const text = selectedHistory[field] || "";
  const label = field === "summary" ? "Recap copied to clipboard." : "Transcript copied to clipboard.";
  await copyText(text, label);
}

/* Bootstrap & SSE */
async function bootstrap() {
  const [aRes, nRes, spRes, hRes, sRes, fcRes, cRes, calRes] = await Promise.all([
    fetch("/actions", { credentials: "same-origin" }),
    fetch("/notes", { credentials: "same-origin" }),
    fetch("/speakers", { credentials: "same-origin" }),
    fetch("/health", { credentials: "same-origin" }),
    fetch("/sessions", { credentials: "same-origin" }),
    fetch("/factchecks", { credentials: "same-origin" }),
    fetch("/coach", { credentials: "same-origin" }),
    fetch("/calendar/upcoming", { credentials: "same-origin" })
  ]);
  if (aRes.ok) {
    actionsMap.clear();
    const data = await aRes.json();
    for (const a of (data.actions || [])) actionsMap.set(a.id, a);
    renderActions();
  }
  if (nRes.ok) {
    const data = await nRes.json();
    notesLines = data.lines || [];
    renderNotes();
  }
  if (spRes.ok) {
    const data = await spRes.json();
    sessionSpeakers = data.session || [];
    enrolledSpeakers = data.enrolled || [];
    suggestedAttendees = data.suggested_names || [];
    renderSpeakers();
  }
  if (hRes.ok) {
    const data = await hRes.json();
    currentSessionId = data.session || "";
    const lbl = document.getElementById("session-label");
    if (lbl && currentSessionId) {
      lbl.textContent = data.session_title
        ? `${data.session_title} • ${formatSessionTitle(currentSessionId)}`
        : formatSessionTitle(currentSessionId);
    }
  }
  if (sRes.ok) {
    const data = await sRes.json();
    sessionsCache = data.sessions || [];
    const badge = document.getElementById("badge-sessions");
    const recordedCount = sessionsCache.filter(s => s.line_count > 0 || s.has_summary).length;
    if (recordedCount > 0) {
      badge.style.display = "inline-block";
      badge.textContent = String(recordedCount);
    }
  }
  if (fcRes.ok) {
    const data = await fcRes.json();
    factChecks = data.factchecks || [];
    renderFactChecks();
  }
  if (cRes.ok) {
    const data = await cRes.json();
    coachMode = data.mode || "off";
    latestCue = (data.cues && data.cues.length) ? data.cues[0] : null;
    renderCoach();
  }
  if (calRes.ok) {
    calendarState = await calRes.json();
    if (!suggestedAttendees.length && calendarState.active && calendarState.active.attendees) {
      suggestedAttendees = calendarState.active.attendees.map(a => a.name);
    }
    renderCalendar();
  }
  renderSafety();
}

function connectEvents() {
  const dot = document.getElementById("conn-dot");
  const actEl = document.getElementById("activity-text");
  const es = new EventSource("/events");
  es.onopen = () => { dot.className = "brand-dot live"; actEl.textContent = "Live"; };
  es.onerror = () => { dot.className = "brand-dot warn"; actEl.textContent = "Reconnecting..."; };
  es.addEventListener("partial", e => {
    const d = JSON.parse(e.data);
    if (d.source === "me" || d.source === "room") {
      partials[d.source] = d.line || "";
      renderPartial();
    }
  });
  es.addEventListener("segment", e => {
    const d = JSON.parse(e.data);
    if (d.source === "me" || d.source === "room") {
      partials[d.source] = "";
      renderPartial();
    }
    if (d.line) { notesLines.push(d.line); renderNotes(); }
    if (d.speaker) refreshSpeakers();
  });
  es.addEventListener("speakers", e => {
    const d = JSON.parse(e.data);
    if (d.session) sessionSpeakers = d.session;
    if (d.enrolled) enrolledSpeakers = d.enrolled;
    renderSpeakers();
    if (d.renamed) refreshNotes();
  });
  es.addEventListener("session", () => {
    partials.me = "";
    partials.room = "";
    renderPartial();
    bootstrap();
  });
  es.addEventListener("action", e => {
    const a = JSON.parse(e.data);
    if (a && a.id != null) { actionsMap.set(a.id, a); renderActions(); }
  });
  es.addEventListener("activity", e => {
    const d = JSON.parse(e.data);
    if (!d.state || d.state === "idle") {
      actEl.textContent = "Live";
    } else if (d.detail) {
      const text = d.detail.toLowerCase().startsWith(String(d.state).toLowerCase())
        ? d.detail
        : `${d.state}: ${d.detail}`;
      actEl.textContent = text.charAt(0).toUpperCase() + text.slice(1);
    } else {
      actEl.textContent = String(d.state).charAt(0).toUpperCase() + String(d.state).slice(1);
    }
  });
  es.addEventListener("factcheck", e => {
    const fc = JSON.parse(e.data);
    if (fc && fc.id != null) {
      factChecks = [fc, ...factChecks.filter(x => x.id !== fc.id)];
      renderFactChecks();
    }
  });
  es.addEventListener("coach", e => {
    const d = JSON.parse(e.data);
    if (d && d.mode) { coachMode = d.mode; renderCoach(); }
  });
  es.addEventListener("cue", e => {
    const c = JSON.parse(e.data);
    if (c && c.text) { latestCue = c; renderCoach(); }
  });
  es.addEventListener("calendar", e => {
    calendarState = JSON.parse(e.data);
    renderCalendar();
  });
  es.addEventListener("safety", e => {
    safetyLog.push(JSON.parse(e.data));
    renderSafety();
  });
}

bootstrap().then(() => {
  connectEvents();
  if (window.location.hash === "#history") switchTab("history");
  else if (window.location.hash === "#voices") switchTab("voices");
});
</script>
</body>
</html>
"""
