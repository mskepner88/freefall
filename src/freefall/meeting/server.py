"""Brain HTTP + SSE server and live approval panel for meeting mode.

Security invariants:
- Binds ONLY to a literal loopback IP (127.0.0.0/8, ::1) or Tailscale IP
  (100.64.0.0/10, fd7a:115c:a1e0::/48). Refuses 0.0.0.0, ::, LAN IPs, and names.
- Requires a 32+ character shared bearer token; refuses to start without one.
- Every endpoint checks the token with constant-time comparison.
- `GET /panel?token=...` sets an HttpOnly, SameSite=Strict cookie and redirects
  to `/panel`. Cookie-authenticated state changes require `X-Freefall-Panel: 1`.
- Activates `MeetingLock` for the server's entire lifetime.
"""

from __future__ import annotations

import hmac
import ipaddress
import json
import logging
import math
import queue
import socket
import threading
import time
from dataclasses import replace
from http import HTTPStatus
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

import httpx

from ..safety.meeting_lock import MeetingLock
from .audio import Chunk
from .config import MIN_TOKEN_LEN, MeetingConfig
from .events import EventBus
from .extract import ActionExtractor, classify_segment, is_probable_echo
from .notes import MeetingNotes, format_timestamp
from .queue import ActionQueue
from .safety import SafetyChecker
from .speakers import SpeakerRegistry
from .summary import generate_meeting_summary, write_summary_file
from .transcribe import Segment, Transcriber

log = logging.getLogger(__name__)

TAILSCALE_V4 = ipaddress.IPv4Network("100.64.0.0/10")
TAILSCALE_V6 = ipaddress.IPv6Network("fd7a:115c:a1e0::/48")
MAX_AUDIO_BYTES = 2 * 1024 * 1024  # 2 MB
COOKIE_NAME = "freefall_meeting_session"
PANEL_HEADER = "X-Freefall-Panel"


def validate_bind_host(host: str) -> str:
    """Allow only literal loopback or Tailscale IP addresses; refuse everything else."""
    raw = (host or "").strip()
    if not raw:
        raise ValueError("meeting serve requires --host / meeting.host (literal Tailscale or loopback IP)")
    bare = raw.strip("[]")
    try:
        ip = ipaddress.ip_address(bare)
    except ValueError:
        raise ValueError(
            f"refused bind host {host!r}: must be a literal loopback or Tailscale IP address (never a hostname)"
        ) from None
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    if ip.is_unspecified:
        raise ValueError(f"refused bind host {host!r}: wildcard bind (0.0.0.0 / ::) is not allowed")
    if ip.is_loopback:
        return str(ip)
    if isinstance(ip, ipaddress.IPv4Address) and ip in TAILSCALE_V4:
        return str(ip)
    if isinstance(ip, ipaddress.IPv6Address) and ip in TAILSCALE_V6:
        return str(ip)
    raise ValueError(
        f"refused bind host {host!r}: only loopback (127.0.0.0/8, ::1) or Tailscale "
        "(100.64.0.0/10, fd7a:115c:a1e0::/48) addresses are permitted"
    )


def validate_token(token: str) -> str:
    if not isinstance(token, str) or len(token) < MIN_TOKEN_LEN or not token.strip():
        raise ValueError(f"meeting server token must be at least {MIN_TOKEN_LEN} characters")
    return token


_PANEL_HTML = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Freefall Meeting Mode</title>
<style>
  :root {
    --bg: #0f1216;
    --surface: #171c22;
    --surface-2: #1e252d;
    --border: #2a333e;
    --text: #e7edf4;
    --muted: #8f9ead;
    --accent: #4c9aff;
    --ok: #2ecc71;
    --warn: #f1c40f;
    --err: #e74c3c;
  }
  * { box-sizing: border-box; }
  body {
    margin: 0;
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
    background: var(--bg);
    color: var(--text);
    line-height: 1.45;
  }
  header {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 12px;
    padding: 12px 18px;
    background: var(--surface);
    border-bottom: 1px solid var(--border);
    position: sticky;
    top: 0;
    z-index: 10;
  }
  header h1 { font-size: 15px; margin: 0; font-weight: 600; }
  .status-bar { display: flex; align-items: center; gap: 10px; font-size: 13px; color: var(--muted); }
  .pill {
    display: inline-block;
    padding: 2px 9px;
    border-radius: 999px;
    font-size: 11px;
    font-weight: 600;
    text-transform: uppercase;
    letter-spacing: 0.03em;
    border: 1px solid var(--border);
    background: var(--surface-2);
    color: var(--text);
  }
  .pill-ok { color: var(--ok); border-color: rgba(46, 204, 113, 0.35); }
  .pill-warn { color: var(--warn); border-color: rgba(241, 196, 15, 0.35); }
  .pill-err { color: var(--err); border-color: rgba(231, 76, 60, 0.35); }
  .pill-accent { color: var(--accent); border-color: rgba(76, 154, 255, 0.35); }
  main {
    display: grid;
    grid-template-columns: 1.15fr 0.85fr;
    gap: 16px;
    padding: 16px 18px;
    max-width: 1280px;
    margin: 0 auto;
  }
  @media (max-width: 820px) { main { grid-template-columns: 1fr; } }
  section {
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: 10px;
    padding: 14px;
    display: flex;
    flex-direction: column;
    gap: 10px;
  }
  h2 {
    margin: 0;
    font-size: 13px;
    text-transform: uppercase;
    letter-spacing: 0.05em;
    color: var(--muted);
  }
  .card {
    background: var(--surface-2);
    border: 1px solid var(--border);
    border-radius: 8px;
    padding: 10px 12px;
    display: flex;
    flex-direction: column;
    gap: 6px;
  }
  .card-head {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
    flex-wrap: wrap;
  }
  .card-title { font-weight: 600; font-size: 14px; }
  .card-meta { font-size: 12px; color: var(--muted); }
  .card-details { font-size: 13px; color: #cfd8e3; white-space: pre-wrap; }
  .btn-row { display: flex; gap: 8px; margin-top: 4px; }
  button {
    cursor: pointer;
    border-radius: 6px;
    padding: 5px 12px;
    font-size: 12px;
    font-weight: 600;
    border: 1px solid var(--border);
    background: var(--surface);
    color: var(--text);
  }
  button.approve { background: rgba(46, 204, 113, 0.16); border-color: rgba(46, 204, 113, 0.45); color: #8af2b3; }
  button.reject { background: rgba(231, 76, 60, 0.14); border-color: rgba(231, 76, 60, 0.45); color: #f6a59c; }
  button:hover { filter: brightness(1.12); }
  #notes-box {
    font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
    font-size: 12px;
    max-height: 440px;
    overflow-y: auto;
    background: #0c0f13;
    border: 1px solid var(--border);
    border-radius: 8px;
    padding: 10px;
    white-space: pre-wrap;
  }
  .preview-box {
    font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
    font-size: 12px;
    max-height: 220px;
    overflow-y: auto;
    background: #0c0f13;
    border: 1px solid var(--border);
    border-radius: 6px;
    padding: 8px 10px;
    white-space: pre-wrap;
    margin-top: 6px;
  }
  .edit-form {
    display: flex;
    flex-direction: column;
    gap: 6px;
    margin-top: 6px;
    padding-top: 8px;
    border-top: 1px solid var(--border);
  }
  .edit-form input, .edit-form textarea {
    width: 100%;
    background: #0c0f13;
    color: var(--text);
    border: 1px solid var(--border);
    border-radius: 6px;
    padding: 6px 8px;
    font: inherit;
    font-size: 13px;
  }
  .edit-form textarea { min-height: 64px; resize: vertical; }
  #live-partial {
    font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
    font-size: 12px;
    color: var(--accent);
    background: rgba(76, 154, 255, 0.08);
    border: 1px solid rgba(76, 154, 255, 0.28);
    border-radius: 6px;
    padding: 6px 10px;
    display: none;
    white-space: pre-wrap;
  }
  #toast {
    font-size: 12px;
    color: var(--text);
    background: var(--surface-2);
    border: 1px solid var(--border);
    border-radius: 8px;
    padding: 8px 12px;
    display: none;
  }
  .speaker-bar {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 6px;
  }
  .speaker-pill {
    cursor: pointer;
    padding: 3px 10px;
    border-radius: 999px;
    font-size: 11px;
    font-weight: 600;
    border: 1px solid var(--border);
    background: var(--surface-2);
    color: var(--text);
  }
  .speaker-pill.named { border-color: rgba(46, 204, 113, 0.45); color: #8af2b3; }
  .speaker-pill.anon { border-color: rgba(76, 154, 255, 0.45); color: var(--accent); }
  .rename-row {
    display: none;
    align-items: center;
    gap: 6px;
    flex-wrap: wrap;
  }
  .rename-row input {
    background: #0c0f13;
    color: var(--text);
    border: 1px solid var(--border);
    border-radius: 6px;
    padding: 4px 8px;
    font-size: 12px;
  }
  .session-row {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
    padding: 7px 10px;
    border-radius: 7px;
    border: 1px solid var(--border);
    background: var(--surface-2);
    cursor: pointer;
    font-size: 12px;
  }
  .session-row:hover { filter: brightness(1.1); }
  .empty { font-size: 13px; color: var(--muted); }
</style>
</head>
<body>
<header>
  <h1>Freefall Meeting Mode (Never Acts)</h1>
  <div class="status-bar">
    <button onclick="toggleHistory()">Past Meetings</button>
    <button onclick="generateSummary()">Recap</button>
    <span id="activity-text">idle</span>
    <span id="conn-pill" class="pill pill-accent">connecting</span>
  </div>
</header>
<main>
  <section>
    <h2>Actions &amp; Approvals</h2>
    <div id="toast"></div>
    <div id="actions-list"><div class="empty">No actions yet.</div></div>
  </section>
  <section>
    <div id="history-section" style="display:none; flex-direction:column; gap:8px;">
      <div class="card-head">
        <h2>Past Meetings</h2>
        <button onclick="toggleHistory()">Close</button>
      </div>
      <div id="history-list" style="display:flex; flex-direction:column; gap:6px; max-height:180px; overflow-y:auto;"></div>
      <div id="history-detail" style="display:none; flex-direction:column; gap:6px;">
        <div class="card-head">
          <span id="history-detail-title" class="card-meta"></span>
          <div class="btn-row" style="margin:0">
            <button onclick="copyHistoryField('summary')">Copy Recap</button>
            <button onclick="copyHistoryField('notes')">Copy Notes</button>
          </div>
        </div>
        <div id="history-detail-box" class="preview-box"></div>
      </div>
    </div>
    <div id="summary-section" style="display:none; flex-direction:column; gap:8px;">
      <div class="card-head">
        <h2>Meeting Recap</h2>
        <button onclick="copySummary()">Copy Markdown</button>
      </div>
      <div id="summary-box" class="preview-box"></div>
    </div>
    <div class="card-head">
      <h2>Live Transcript</h2>
      <span id="session-label" class="card-meta"></span>
    </div>
    <div id="speakers-bar" class="speaker-bar" style="display:none"></div>
    <div id="rename-row" class="rename-row">
      <span id="rename-prompt" class="card-meta"></span>
      <input id="rename-input" placeholder="e.g. Linda or Chuck" onkeydown="if(event.key==='Enter')submitRename()">
      <button class="approve" onclick="submitRename()">Save Voice</button>
      <button onclick="cancelRename()">Cancel</button>
    </div>
    <div id="notes-box">Waiting for speech...</div>
    <div id="live-partial"></div>
    <h2>Safety Log</h2>
    <div id="safety-list"><div class="empty">No safety checks yet.</div></div>
  </section>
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
let renameTarget = null;
let selectedHistory = null;
let toastTimer = null;

function showToast(msg) {
  const el = document.getElementById("toast");
  if (!el) return;
  el.textContent = msg;
  el.style.display = "block";
  if (toastTimer) clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { el.style.display = "none"; }, 4500);
}

function linkifyOutput(text) {
  const safe = esc(text);
  return safe.replace(/(https?:\\/\\/[^\\s<]+)/g, '<a href="$1" target="_blank" rel="noopener" style="color:var(--accent)">$1</a>');
}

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
    el.textContent = lines.join("\\n");
  }
}

function esc(s) {
  return String(s == null ? "" : s)
    .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;").replace(/'/g, "&#39;");
}

function stateClass(st) {
  if (st === "done" || st === "approved") return "pill-ok";
  if (st === "failed" || st === "rejected") return "pill-err";
  if (st === "running") return "pill-accent";
  return "pill-warn";
}

function renderActions() {
  const el = document.getElementById("actions-list");
  const items = Array.from(actionsMap.values()).sort((a, b) => b.id - a.id);
  if (!items.length) {
    el.innerHTML = '<div class="empty">No actions yet.</div>';
    return;
  }
  el.innerHTML = items.map(a => {
    const waiting = a.state === "proposed" || a.state === "draft_ready";
    const safety = a.safety_verdict
      ? `<span class="pill ${a.safety_verdict === 'allow' ? 'pill-ok' : (a.safety_verdict === 'refuse' ? 'pill-err' : 'pill-warn')}">safety: ${esc(a.safety_verdict)}</span>`
      : "";
    const err = a.error ? `<div class="card-meta">Note: ${esc(a.error)}</div>` : "";
    const out = a.output ? `<div class="card-meta" style="color:var(--ok)">${linkifyOutput(a.output)}</div>` : "";
    const hasPreview = Boolean(a.draft_path || a.log_path);
    const previewText = openPreviews.get(a.id);
    const previewHtml = previewText != null ? `<div class="preview-box">${esc(previewText)}</div>` : "";
    const editing = waiting && openEdits.has(a.id);
    const editHtml = editing
      ? `<div class="edit-form">
           <input id="edit-title-${a.id}" value="${esc(a.title)}" placeholder="Title">
           ${a.kind === "email" ? `<input id="edit-to-${a.id}" value="${esc((a.to || []).join(', '))}" placeholder="To (comma-separated emails)">` : ""}
           <textarea id="edit-details-${a.id}" placeholder="Details">${esc(a.details || "")}</textarea>
           <div class="btn-row">
             <button class="approve" onclick="saveEdit(${a.id}, '${esc(a.kind)}')">Save</button>
             <button onclick="toggleEdit(${a.id})">Cancel</button>
           </div>
         </div>`
      : "";
    const btns = `<div class="btn-row">
      ${waiting ? `<button class="approve" onclick="act(${a.id}, 'approve')">Approve</button>` : ""}
      ${waiting ? `<button class="reject" onclick="act(${a.id}, 'reject')">Reject</button>` : ""}
      ${waiting ? `<button onclick="toggleEdit(${a.id})">${editing ? "Close Edit" : "Edit"}</button>` : ""}
      ${hasPreview ? `<button onclick="togglePreview(${a.id}, ${Boolean(a.draft_path)})">${previewText != null ? "Hide Preview" : (a.draft_path ? "Preview Draft" : "View Log")}</button>` : ""}
      ${a.draft_path ? `<button onclick="copyDraft(${a.id})">Copy Draft</button>` : ""}
    </div>`;
    return `<div class="card">
      <div class="card-head">
        <span class="card-title">#${a.id} ${esc(a.title)}</span>
        <div>
          <span class="pill">${esc(a.kind)}</span>
          <span class="pill ${stateClass(a.state)}">${esc(a.state)}</span>
          ${safety}
        </div>
      </div>
      ${a.details ? `<div class="card-details">${esc(a.details)}</div>` : ""}
      ${out}
      ${err}
      ${btns}
      ${editHtml}
      ${previewHtml}
    </div>`;
  }).join("");
}

function renderNotes() {
  const box = document.getElementById("notes-box");
  box.textContent = notesLines.length ? notesLines.slice(-200).join("\\n") : "Waiting for speech...";
  box.scrollTop = box.scrollHeight;
}

function renderSafety() {
  const el = document.getElementById("safety-list");
  if (!safetyLog.length) {
    el.innerHTML = '<div class="empty">No safety checks yet.</div>';
    return;
  }
  el.innerHTML = safetyLog.slice(-10).reverse().map(ev =>
    `<div class="card">
       <div class="card-head">
         <span class="card-meta">#${esc(ev.action_id)} ${esc(ev.title)}</span>
         <span class="pill ${ev.verdict === 'allow' ? 'pill-ok' : (ev.verdict === 'refuse' ? 'pill-err' : 'pill-warn')}">${esc(ev.verdict)}</span>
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

async function copyDraft(id) {
  const res = await fetch(`/actions/${id}/draft`, { credentials: "same-origin" });
  if (res.ok && navigator.clipboard) {
    await navigator.clipboard.writeText(await res.text());
    showToast(`Copied draft #${id} to clipboard.`);
  }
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

async function generateSummary() {
  const sec = document.getElementById("summary-section");
  const box = document.getElementById("summary-box");
  sec.style.display = "flex";
  box.textContent = "Generating recap...";
  const res = await fetch("/summary", {
    method: "POST",
    headers: { "X-Freefall-Panel": "1" },
    credentials: "same-origin"
  });
  if (res.ok) {
    const data = await res.json();
    latestSummary = data.summary || "";
    box.textContent = latestSummary || "(empty recap)";
  } else {
    box.textContent = `Recap failed (HTTP ${res.status})`;
  }
}

async function copySummary() {
  if (latestSummary && navigator.clipboard) {
    await navigator.clipboard.writeText(latestSummary);
    showToast("Meeting recap copied to clipboard.");
  }
}

function renderSpeakers() {
  const bar = document.getElementById("speakers-bar");
  if (!sessionSpeakers.length) {
    bar.style.display = "none";
    return;
  }
  bar.style.display = "flex";
  bar.innerHTML = '<span class="card-meta">Voices (click to name):</span>' + sessionSpeakers.map(sp => {
    const cls = sp.enrolled ? "named" : "anon";
    return `<button class="speaker-pill ${cls}" onclick="startRename('${esc(sp.name)}')">${esc(sp.name)}</button>`;
  }).join("");
}

function startRename(label) {
  renameTarget = label;
  document.getElementById("rename-prompt").textContent = `Name "${label}":`;
  const inp = document.getElementById("rename-input");
  inp.value = label.startsWith("Speaker ") ? "" : label;
  document.getElementById("rename-row").style.display = "flex";
  inp.focus();
}

function cancelRename() {
  renameTarget = null;
  document.getElementById("rename-row").style.display = "none";
}

async function submitRename() {
  if (!renameTarget) return;
  const newName = (document.getElementById("rename-input").value || "").trim();
  if (!newName) return;
  const res = await fetch("/speakers/rename", {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-Freefall-Panel": "1" },
    credentials: "same-origin",
    body: JSON.stringify({ from: renameTarget, to: newName })
  });
  if (res.ok) {
    showToast(`Saved voiceprint "${newName}" and updated transcript.`);
    cancelRename();
    await bootstrap();
  } else {
    const err = await res.json().catch(() => ({}));
    showToast(err.error || "Could not rename speaker.");
  }
}

async function toggleHistory() {
  const sec = document.getElementById("history-section");
  if (sec.style.display === "flex") {
    sec.style.display = "none";
    return;
  }
  sec.style.display = "flex";
  const listEl = document.getElementById("history-list");
  listEl.innerHTML = '<div class="empty">Loading past meetings...</div>';
  const res = await fetch("/sessions", { credentials: "same-origin" });
  if (!res.ok) {
    listEl.innerHTML = '<div class="empty">Could not load sessions.</div>';
    return;
  }
  const data = await res.json();
  const sessions = data.sessions || [];
  if (!sessions.length) {
    listEl.innerHTML = '<div class="empty">No recorded meetings yet.</div>';
    return;
  }
  listEl.innerHTML = sessions.map(s => {
    const badge = s.current ? '<span class="pill pill-ok">current</span>' : (s.has_summary ? '<span class="pill pill-accent">recap</span>' : '');
    return `<div class="session-row" onclick="loadHistorySession('${esc(s.id)}')">
      <span>${esc(s.id)}</span>
      <span>${badge} <span class="card-meta">${s.action_count} actions</span></span>
    </div>`;
  }).join("");
}

async function loadHistorySession(id) {
  const res = await fetch(`/sessions/${encodeURIComponent(id)}`, { credentials: "same-origin" });
  if (!res.ok) return;
  selectedHistory = await res.json();
  document.getElementById("history-detail").style.display = "flex";
  document.getElementById("history-detail-title").textContent = `Session ${id}`;
  const combined = (selectedHistory.summary ? selectedHistory.summary + "\\n---\\n\\n" : "") + (selectedHistory.notes || "(no notes)");
  document.getElementById("history-detail-box").textContent = combined;
}

async function copyHistoryField(field) {
  if (!selectedHistory || !navigator.clipboard) return;
  const text = selectedHistory[field] || "";
  if (text) {
    await navigator.clipboard.writeText(text);
    showToast(`Copied ${field} for ${selectedHistory.id}.`);
  }
}

async function bootstrap() {
  const [aRes, nRes, spRes, hRes] = await Promise.all([
    fetch("/actions", { credentials: "same-origin" }),
    fetch("/notes", { credentials: "same-origin" }),
    fetch("/speakers", { credentials: "same-origin" }),
    fetch("/health", { credentials: "same-origin" })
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
    renderSpeakers();
  }
  if (hRes.ok) {
    const data = await hRes.json();
    const lbl = document.getElementById("session-label");
    if (lbl && data.session) lbl.textContent = data.session;
  }
}

function connectEvents() {
  const pill = document.getElementById("conn-pill");
  const es = new EventSource("/events");
  es.onopen = () => { pill.textContent = "live"; pill.className = "pill pill-ok"; };
  es.onerror = () => { pill.textContent = "reconnecting"; pill.className = "pill pill-warn"; };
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
    if (d.speaker) {
      fetch("/speakers", { credentials: "same-origin" })
        .then(r => r.ok ? r.json() : null)
        .then(data => { if (data) { sessionSpeakers = data.session || []; renderSpeakers(); } });
    }
  });
  es.addEventListener("speakers", e => {
    const d = JSON.parse(e.data);
    if (d.session) { sessionSpeakers = d.session; renderSpeakers(); }
    if (d.renamed) {
      fetch("/notes", { credentials: "same-origin" })
        .then(r => r.ok ? r.json() : null)
        .then(data => { if (data) { notesLines = data.lines || []; renderNotes(); } });
    }
  });
  es.addEventListener("session", () => {
    partials.me = ""; partials.room = ""; renderPartial();
    bootstrap();
  });
  es.addEventListener("action", e => {
    const a = JSON.parse(e.data);
    if (a && a.id != null) { actionsMap.set(a.id, a); renderActions(); }
  });
  es.addEventListener("activity", e => {
    const d = JSON.parse(e.data);
    document.getElementById("activity-text").textContent = d.detail ? `${d.state}: ${d.detail}` : (d.state || "idle");
  });
  es.addEventListener("safety", e => {
    safetyLog.push(JSON.parse(e.data));
    renderSafety();
  });
}

bootstrap().then(() => {
  connectEvents();
  if (window.location.hash === "#history") toggleHistory();
});
</script>
</body>
</html>
"""


class MeetingBrain:
    """Coordinates transcription, rolling notes, owner-only commands, extraction, safety, and queue."""

    def __init__(
        self,
        config: MeetingConfig,
        *,
        transcriber: Transcriber | None = None,
        extractor: ActionExtractor | None = None,
        safety_checker: SafetyChecker | None = None,
        event_bus: EventBus | None = None,
        speaker_registry: SpeakerRegistry | None = None,
        session_dir: str | Path | None = None,
        coding_cli_binary: str | None = None,
    ):
        self.config = config
        self._coding_cli_binary = coding_cli_binary
        self.event_bus = event_bus or EventBus()
        self.transcriber = transcriber or Transcriber(config.stt)
        self.speaker_registry: SpeakerRegistry | None = speaker_registry
        if self.speaker_registry is None and config.speaker_id:
            self.speaker_registry = SpeakerRegistry(voices_path=config.voices_path or None)
        self.notes = MeetingNotes(config.resolved_notes_dir(), session_dir=session_dir)
        self.safety_checker = safety_checker or SafetyChecker(
            llm_base_url=config.llm_base_url,
            reviewer_model=config.reviewer_model,
            llm_key=config.resolve_llm_key(),
            coding_repo=config.coding_repo,
            event_bus=self.event_bus,
            reasoning_effort=config.reasoning_effort,
        )
        self.extractor = extractor or ActionExtractor(
            llm_base_url=config.llm_base_url,
            llm_model=config.llm_model,
            llm_key=config.resolve_llm_key(),
            wake_word=config.wake_word,
            reasoning_effort=config.reasoning_effort,
        )
        self.queue = ActionQueue(
            self.notes.session_dir,
            config=config,
            event_bus=self.event_bus,
            safety_checker=self.safety_checker,
            on_action_created=self._on_action_created,
            coding_cli_binary=coding_cli_binary,
        )
        for existing in self.queue.list_actions(newest_first=False):
            self.extractor.remember_title(existing.title)

        self._audio_q: queue.Queue[tuple[Chunk, bool] | None] = queue.Queue()
        self._state_lock = threading.RLock()
        self._extract_lock = threading.Lock()
        self._stop_event = threading.Event()
        self._pending_audio = 0
        self._extracting = False
        self._unextracted_segments = 0
        self._pending_commands: list[tuple[Segment, str]] = []
        self._idle_cond = threading.Condition(self._state_lock)

        self._audio_thread = threading.Thread(target=self._audio_worker, name="meeting-audio", daemon=True)
        self._extract_thread = threading.Thread(target=self._extract_timer_loop, name="meeting-extract", daemon=True)
        self._started = False

    def _on_action_created(self, item) -> None:
        self.notes.append_action(item.id, item.kind, item.title)

    def start_workers(self) -> None:
        if self._started:
            return
        self._started = True
        self.transcriber.preload()
        if self.speaker_registry is not None:
            self.speaker_registry.preload()
        self._audio_thread.start()
        self._extract_thread.start()

    def start_new_session(self) -> dict[str, Any]:
        """Finish any previous session with segments and roll over to a fresh timestamped folder."""
        self.flush(timeout=15.0)
        had_segments = self.notes.segment_count() > 0
        had_actions = bool(self.queue.list_actions(newest_first=False))
        if had_segments:
            self.notes.close()
            if not (self.notes.session_dir / "summary.md").is_file():
                try:
                    self.generate_summary(timeout=httpx.Timeout(10.0, connect=1.0))
                except Exception as exc:
                    log.warning("session rollover summary failed: %s", exc)

        old_empty_dir: Path | None = None
        with self._state_lock:
            old_notes = self.notes
            old_queue = self.queue
            old_queue.shutdown(wait=True)
            if not had_segments and not had_actions:
                old_empty_dir = old_notes.session_dir

            self.notes = MeetingNotes(self.config.resolved_notes_dir())
            self.extractor = ActionExtractor(
                llm_base_url=self.config.llm_base_url,
                llm_model=self.config.llm_model,
                llm_key=self.config.resolve_llm_key(),
                wake_word=self.config.wake_word,
                reasoning_effort=self.config.reasoning_effort,
            )
            self.queue = ActionQueue(
                self.notes.session_dir,
                config=self.config,
                event_bus=self.event_bus,
                safety_checker=self.safety_checker,
                on_action_created=self._on_action_created,
                coding_cli_binary=self._coding_cli_binary,
            )
            self._unextracted_segments = 0
            self._pending_commands.clear()
            if self.speaker_registry is not None:
                self.speaker_registry.reset_session()
            sid = self.notes.session_dir.name
            new_dir = self.notes.session_dir

        if old_empty_dir is not None and old_empty_dir != new_dir:
            try:
                for child in old_empty_dir.iterdir():
                    if child.is_file() and child.name in ("notes.md", "actions.jsonl"):
                        child.unlink(missing_ok=True)
                old_empty_dir.rmdir()
            except OSError:
                pass

        self.event_bus.publish("session", {"session": sid})
        return {"session": sid, "notes_dir": str(new_dir)}

    def finish_session(self) -> dict[str, Any]:
        """Flush pending audio/extraction, mark `Meeting ended`, and generate `summary.md`."""
        self.flush(timeout=20.0)
        self.notes.close()
        summary = ""
        if self.notes.segment_count() > 0:
            summary = self.generate_summary(timeout=httpx.Timeout(20.0, connect=1.0))
        return {"session": self.notes.session_dir.name, "summary": summary}

    def list_sessions(self, limit: int = 50) -> list[dict[str, Any]]:
        base = self.config.resolved_notes_dir()
        if not base.is_dir():
            return []
        current_name = self.notes.session_dir.name
        rows: list[dict[str, Any]] = []
        for entry in sorted(base.iterdir(), key=lambda p: p.name, reverse=True):
            if not entry.is_dir() or entry.name.startswith("."):
                continue
            notes_file = entry / "notes.md"
            summary_file = entry / "summary.md"
            journal_file = entry / "actions.jsonl"
            if not notes_file.is_file() and entry.name != current_name:
                continue
            action_count = 0
            if journal_file.is_file():
                for ln in journal_file.read_text(encoding="utf-8").splitlines():
                    if '"op": "create"' in ln or '"op":"create"' in ln:
                        action_count += 1
            rows.append(
                {
                    "id": entry.name,
                    "current": entry.name == current_name,
                    "has_notes": notes_file.is_file(),
                    "has_summary": summary_file.is_file(),
                    "action_count": action_count,
                    "bytes": notes_file.stat().st_size if notes_file.is_file() else 0,
                }
            )
            if len(rows) >= limit:
                break
        return rows

    def get_session_detail(self, session_id: str) -> dict[str, Any] | None:
        clean = (session_id or "").strip()
        if not clean or "/" in clean or "\\" in clean or clean in (".", "..") or ".." in clean:
            return None
        base = self.config.resolved_notes_dir().resolve()
        target = (base / clean).resolve()
        if target.parent != base or not target.is_dir():
            return None
        notes_file = target / "notes.md"
        summary_file = target / "summary.md"
        notes_text = notes_file.read_text(encoding="utf-8") if notes_file.is_file() else ""
        summary_text = summary_file.read_text(encoding="utf-8") if summary_file.is_file() else ""
        return {
            "id": clean,
            "notes": notes_text,
            "summary": summary_text,
            "current": clean == self.notes.session_dir.name,
        }

    def rename_speaker(self, old_label: str, new_name: str) -> dict[str, Any]:
        if self.speaker_registry is None:
            self.speaker_registry = SpeakerRegistry(voices_path=self.config.voices_path or None)
        res = self.speaker_registry.rename(old_label, new_name, persist=True)
        replaced = self.notes.rename_speaker(res["from"], res["to"])
        res["replaced_lines"] = replaced
        speakers_state = self.speaker_registry.list_speakers()
        self.event_bus.publish("speakers", {"renamed": res, **speakers_state})
        return {**res, **speakers_state}

    def generate_summary(self, *, timeout: float | httpx.Timeout = 30.0) -> str:
        """Generate and persist `summary.md` in the session directory."""
        self.event_bus.publish("activity", {"state": "summarizing", "detail": "generating meeting recap"})
        try:
            content = generate_meeting_summary(
                self.notes.tail(200),
                self.queue.list_actions(newest_first=False),
                llm_base_url=self.config.llm_base_url,
                llm_model=self.config.llm_model,
                llm_key=self.config.resolve_llm_key(),
                reasoning_effort=self.config.reasoning_effort,
                timeout_s=timeout,
            )
            write_summary_file(self.notes.session_dir, content)
            return content
        finally:
            self.event_bus.publish("activity", {"state": "idle", "detail": ""})

    def read_summary(self) -> str:
        path = self.notes.session_dir / "summary.md"
        if path.is_file():
            return path.read_text(encoding="utf-8")
        return ""

    def stop_workers(self) -> None:
        self._stop_event.set()
        if self._started:
            self._audio_q.put(None)
            self._audio_thread.join(timeout=5.0)
            self._extract_thread.join(timeout=5.0)
        self.queue.shutdown(wait=True)
        self.notes.close()
        if self.notes.segment_count() > 0 and not (self.notes.session_dir / "summary.md").is_file():
            try:
                self.generate_summary(timeout=httpx.Timeout(10.0, connect=1.0))
            except Exception as exc:
                log.warning("end-of-meeting recap failed: %s", exc)
        self.event_bus.close()

    def enqueue_audio(self, chunk: Chunk, *, partial: bool = False) -> None:
        with self._state_lock:
            self._pending_audio += 1
        self._audio_q.put((chunk, partial))

    def _audio_worker(self) -> None:
        while True:
            item = self._audio_q.get()
            if item is None:
                self._audio_q.task_done()
                return
            chunk, is_partial = item
            try:
                if is_partial:
                    seg = self.transcriber.transcribe(chunk)
                    if seg is not None:
                        label = "Me (speaking)" if seg.source == "me" else "Room (speaking)"
                        self.event_bus.publish(
                            "partial",
                            {
                                "t": seg.t,
                                "source": seg.source,
                                "text": seg.text,
                                "line": f"[{format_timestamp(seg.t)}] {label}: {seg.text}",
                            },
                        )
                else:
                    self.event_bus.publish("activity", {"state": "transcribing", "detail": f"{chunk.source} chunk"})
                    seg = self.transcriber.transcribe(chunk)
                    if seg is not None:
                        if seg.source == "room" and self.speaker_registry is not None:
                            try:
                                sp = self.speaker_registry.identify(chunk.pcm16_mono_16k)
                                if sp:
                                    seg = replace(seg, speaker=sp)
                            except Exception as exc:
                                log.warning("speaker identification failed: %s", exc)
                        self.process_segment(seg)
            except Exception as exc:
                log.warning("meeting audio transcription failed: %s", exc)
            finally:
                if not is_partial:
                    self.event_bus.publish("activity", {"state": "idle", "detail": ""})
                with self._idle_cond:
                    self._pending_audio = max(0, self._pending_audio - 1)
                    if self._pending_audio == 0:
                        self._idle_cond.notify_all()
                self._audio_q.task_done()

    def process_segment(self, segment: Segment) -> list[Any]:
        """Record a transcribed segment, enforce owner-only commands, and return any newly queued actions."""
        recent_before = self.notes.recent_segments(1.0)
        line = self.notes.append_segment(segment)
        if not line:
            return []
        self.event_bus.publish(
            "segment",
            {
                "t": segment.t,
                "source": segment.source,
                "speaker": segment.speaker,
                "text": segment.text,
                "ptt": segment.ptt,
                "line": line,
            },
        )
        if is_probable_echo(segment, recent_before):
            self.event_bus.publish(
                "safety",
                {
                    "action_id": None,
                    "kind": "echo",
                    "title": segment.text[:80],
                    "verdict": "refuse",
                    "reason": "ignored probable speaker echo from Room audio",
                    "stage": "echo",
                    "rule_verdict": "refuse",
                    "reviewer_verdict": None,
                },
            )
            return []
        match = classify_segment(segment, wake_word=self.config.wake_word)
        if match.directive == "approve":
            waiting = self.queue.newest_waiting()
            if waiting is not None:
                try:
                    self.queue.approve(waiting.id, by_user=True)
                except (PermissionError, ValueError, KeyError) as exc:
                    log.warning("voice approve failed for action #%s: %s", waiting.id, exc)
            return []
        if match.directive == "reject":
            waiting = self.queue.newest_waiting()
            if waiting is not None:
                try:
                    self.queue.reject(waiting.id, reason="rejected by owner command")
                except (ValueError, KeyError) as exc:
                    log.warning("voice reject failed for action #%s: %s", waiting.id, exc)
            return []
        if match.directive == "command":
            with self._state_lock:
                self._pending_commands.append((segment, match.command_text))
                self._unextracted_segments += 1
            return self.run_extraction_once()

        with self._state_lock:
            self._unextracted_segments += 1
        return []

    def run_extraction_once(self) -> list[Any]:
        """Run one extraction cycle over recent context and any pending owner commands."""
        with self._extract_lock:
            with self._state_lock:
                if self._unextracted_segments == 0 and not self._pending_commands:
                    return []
                commands = list(self._pending_commands)
                self._pending_commands.clear()
                self._unextracted_segments = 0
                self._extracting = True
            created = []
            try:
                self.event_bus.publish("activity", {"state": "extracting", "detail": "extracting action items"})
                recent = self.notes.recent_segments(self.config.context_minutes)
                extracted = self.extractor.extract(recent, commands=commands)
                for act in extracted:
                    item = self.queue.propose(
                        act.kind,
                        act.title,
                        act.details,
                        owner=act.owner,
                        to=act.to,
                        from_command=act.from_command,
                    )
                    created.append(item)
            finally:
                self.event_bus.publish("activity", {"state": "idle", "detail": ""})
                with self._idle_cond:
                    self._extracting = False
                    self._idle_cond.notify_all()
            return created

    def _extract_timer_loop(self) -> None:
        interval = max(1.0, float(self.config.extract_every_seconds))
        while not self._stop_event.wait(timeout=interval):
            try:
                self.run_extraction_once()
            except Exception as exc:
                log.warning("periodic action extraction error: %s", exc)

    def flush(self, timeout: float = 30.0) -> bool:
        """Drain pending audio, run extraction on new segments, and wait for queue workers."""
        deadline = time.monotonic() + timeout
        with self._idle_cond:
            while self._pending_audio > 0:
                rem = deadline - time.monotonic()
                if rem <= 0:
                    return False
                self._idle_cond.wait(timeout=rem)
        self.run_extraction_once()
        rem = max(0.1, deadline - time.monotonic())
        return self.queue.wait_idle(timeout=rem)

    def is_idle(self) -> bool:
        with self._state_lock:
            return (
                self._pending_audio == 0
                and not self._extracting
                and self._unextracted_segments == 0
                and self.queue.is_idle()
            )

    def health_payload(self) -> dict[str, Any]:
        with self._state_lock:
            return {
                "ok": True,
                "idle": self.is_idle(),
                "session": self.notes.session_dir.name,
                "speaker_id": self.speaker_registry is not None,
                "pending_audio": self._pending_audio,
                "active_workers": self.queue.active_workers(),
                "extracting": self._extracting,
            }


class _DualStackThreadingHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, server_address, handler_cls, brain: MeetingBrain, token: str, heartbeat_s: float):
        host, _ = server_address
        ip = ipaddress.ip_address(host)
        self.address_family = socket.AF_INET6 if isinstance(ip, ipaddress.IPv6Address) else socket.AF_INET
        self.brain = brain
        self.token = token
        self.heartbeat_s = heartbeat_s
        super().__init__(server_address, handler_cls)


class _MeetingRequestHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server: _DualStackThreadingHTTPServer

    def log_message(self, format: str, *args) -> None:
        # Never log raw query strings (which may include ?token= on /panel).
        log.debug("meeting-http %s %s", self.command, urlsplit(self.path).path)

    def _send_json(self, status: int, payload: dict[str, Any], extra_headers: dict[str, str] | None = None) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        if int(status) >= 400:
            self.close_connection = True
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        if int(status) >= 400:
            self.send_header("Connection", "close")
        if extra_headers:
            for k, v in extra_headers.items():
                self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _send_bytes(
        self,
        status: int,
        body: bytes,
        content_type: str,
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        if extra_headers:
            for k, v in extra_headers.items():
                self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _bearer_valid(self) -> bool:
        auth = self.headers.get("Authorization", "")
        if not auth.startswith("Bearer "):
            return False
        candidate = auth[7:]
        return hmac.compare_digest(candidate, self.server.token)

    def _cookie_valid(self) -> bool:
        raw_cookie = self.headers.get("Cookie", "")
        if not raw_cookie:
            return False
        jar = SimpleCookie()
        try:
            jar.load(raw_cookie)
        except Exception:
            return False
        morsel = jar.get(COOKIE_NAME)
        if morsel is None:
            return False
        return hmac.compare_digest(morsel.value, self.server.token)

    def _authenticate(self, *, mutating: bool = False) -> bool:
        if self._bearer_valid():
            return True
        if self._cookie_valid():
            if mutating and self.headers.get(PANEL_HEADER) != "1":
                self._send_json(HTTPStatus.FORBIDDEN, {"error": f"missing {PANEL_HEADER}: 1 header"})
                return False
            return True
        self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "unauthorized"})
        return False

    def _parse_action_route(self, path: str) -> tuple[int, str] | None:
        parts = [p for p in path.split("/") if p]
        if len(parts) == 3 and parts[0] == "actions":
            try:
                return int(parts[1]), parts[2]
            except ValueError:
                return None
        return None

    def do_GET(self) -> None:
        parsed = urlsplit(self.path)
        path = parsed.path
        qs = parse_qs(parsed.query)

        if path == "/panel":
            query_tokens = qs.get("token")
            if query_tokens:
                tok = query_tokens[0]
                if not hmac.compare_digest(tok, self.server.token):
                    self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "invalid token"})
                    return
                view = (qs.get("view") or [""])[0].strip().lower()
                location = "/panel#history" if view == "history" else "/panel"
                self.send_response(HTTPStatus.FOUND)
                self.send_header("Location", location)
                self.send_header("Set-Cookie", f"{COOKIE_NAME}={self.server.token}; HttpOnly; SameSite=Strict; Path=/")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            if not self._authenticate(mutating=False):
                return
            self._send_bytes(HTTPStatus.OK, _PANEL_HTML.encode("utf-8"), "text/html; charset=utf-8")
            return

        if not self._authenticate(mutating=False):
            return

        if path == "/health":
            self._send_json(HTTPStatus.OK, self.server.brain.health_payload())
            return

        if path == "/actions":
            items = [a.to_dict() for a in self.server.brain.queue.list_actions(newest_first=True)]
            self._send_json(HTTPStatus.OK, {"actions": items})
            return

        if path == "/notes":
            self._send_json(HTTPStatus.OK, {"lines": self.server.brain.notes.tail(200)})
            return

        if path == "/summary":
            self._send_json(HTTPStatus.OK, {"summary": self.server.brain.read_summary()})
            return

        if path == "/sessions":
            self._send_json(HTTPStatus.OK, {"sessions": self.server.brain.list_sessions()})
            return

        if path.startswith("/sessions/"):
            sid = unquote(path[len("/sessions/") :])
            detail = self.server.brain.get_session_detail(sid)
            if detail is None:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "session not found"})
                return
            self._send_json(HTTPStatus.OK, detail)
            return

        if path == "/speakers":
            reg = self.server.brain.speaker_registry
            data = reg.list_speakers() if reg is not None else {"enrolled": [], "session": []}
            self._send_json(HTTPStatus.OK, {"enabled": reg is not None, **data})
            return

        if path == "/events":
            self._handle_sse(qs)
            return

        route = self._parse_action_route(path)
        if route is not None and route[1] == "draft":
            action_id, _ = route
            item = self.server.brain.queue.get(action_id)
            if item is None or not item.draft_path:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "draft not found"})
                return
            draft_file = Path(item.draft_path)
            if not draft_file.is_file():
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "draft file missing"})
                return
            ctype = "message/rfc822" if draft_file.suffix == ".eml" else "text/markdown; charset=utf-8"
            self._send_bytes(HTTPStatus.OK, draft_file.read_bytes(), ctype)
            return

        if route is not None and route[1] == "log":
            action_id, _ = route
            item = self.server.brain.queue.get(action_id)
            if item is None or not item.log_path:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "log not found"})
                return
            log_file = Path(item.log_path)
            if not log_file.is_file():
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "log file missing"})
                return
            self._send_bytes(HTTPStatus.OK, log_file.read_bytes(), "text/plain; charset=utf-8")
            return

        self._send_json(HTTPStatus.NOT_FOUND, {"error": "not found"})

    def _handle_sse(self, qs: dict[str, list[str]]) -> None:
        qs_last = qs.get("last_event_id")
        raw_last = self.headers.get("Last-Event-ID") or (qs_last[0] if qs_last else None)
        last_id: int | None = None
        if raw_last is not None:
            try:
                last_id = int(str(raw_last).strip())
            except ValueError:
                last_id = None

        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "keep-alive")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()

        replay, sub_q = self.server.brain.event_bus.subscribe(last_event_id=last_id)
        try:
            for ev in replay:
                self.wfile.write(ev.to_sse())
            self.wfile.flush()
            while True:
                try:
                    live_ev = sub_q.get(timeout=self.server.heartbeat_s)
                except queue.Empty:
                    self.wfile.write(b": heartbeat\n\n")
                    self.wfile.flush()
                    continue
                if live_ev is None:
                    break
                self.wfile.write(live_ev.to_sse())
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
        finally:
            self.server.brain.event_bus.unsubscribe(sub_q)
            self.close_connection = True

    def do_POST(self) -> None:
        if not self._authenticate(mutating=True):
            return

        parsed = urlsplit(self.path)
        path = parsed.path
        qs = parse_qs(parsed.query)

        if path == "/audio":
            self._handle_audio(qs)
            return

        if path == "/flush":
            ok = self.server.brain.flush(timeout=30.0)
            self._send_json(HTTPStatus.OK, {"ok": ok, **self.server.brain.health_payload()})
            return

        if path == "/summary":
            text = self.server.brain.generate_summary()
            self._send_json(HTTPStatus.OK, {"summary": text})
            return

        if path == "/session/new":
            info = self.server.brain.start_new_session()
            self._send_json(HTTPStatus.OK, info)
            return

        if path == "/session/end":
            info = self.server.brain.finish_session()
            self._send_json(HTTPStatus.OK, info)
            return

        if path == "/speakers/rename":
            raw_len = int(self.headers.get("Content-Length") or 0)
            if raw_len <= 0 or raw_len > 8192:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "invalid rename body size"})
                return
            try:
                payload = json.loads(self.rfile.read(raw_len).decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "invalid JSON body"})
                return
            if not isinstance(payload, dict):
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "body must be JSON object"})
                return
            old_lbl = payload.get("from")
            new_lbl = payload.get("to")
            if not isinstance(old_lbl, str) or not isinstance(new_lbl, str):
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "fields 'from' and 'to' must be strings"})
                return
            try:
                res = self.server.brain.rename_speaker(old_lbl, new_lbl)
            except ValueError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            self._send_json(HTTPStatus.OK, res)
            return

        if path == "/speakers/forget":
            raw_len = int(self.headers.get("Content-Length") or 0)
            if raw_len <= 0 or raw_len > 4096:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "invalid body size"})
                return
            try:
                payload = json.loads(self.rfile.read(raw_len).decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "invalid JSON body"})
                return
            name = payload.get("name") if isinstance(payload, dict) else None
            if not isinstance(name, str) or not name.strip():
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "field 'name' must be a non-empty string"})
                return
            reg = self.server.brain.speaker_registry
            removed = reg.forget(name) if reg is not None else False
            self._send_json(HTTPStatus.OK, {"removed": removed, "name": name.strip()})
            return

        route = self._parse_action_route(path)
        if route is not None:
            action_id, op = route
            try:
                if op == "approve":
                    item = self.server.brain.queue.approve(action_id, by_user=True)
                elif op == "reject":
                    item = self.server.brain.queue.reject(action_id)
                elif op == "done":
                    item = self.server.brain.queue.mark_done(action_id)
                elif op == "edit":
                    raw_len = int(self.headers.get("Content-Length") or 0)
                    if raw_len <= 0 or raw_len > 65536:
                        self._send_json(HTTPStatus.BAD_REQUEST, {"error": "invalid edit body size"})
                        return
                    try:
                        payload = json.loads(self.rfile.read(raw_len).decode("utf-8"))
                    except (UnicodeDecodeError, json.JSONDecodeError):
                        self._send_json(HTTPStatus.BAD_REQUEST, {"error": "invalid JSON body"})
                        return
                    if not isinstance(payload, dict):
                        self._send_json(HTTPStatus.BAD_REQUEST, {"error": "edit body must be a JSON object"})
                        return
                    title = payload.get("title")
                    details = payload.get("details")
                    to_val = payload.get("to")
                    if title is not None and not isinstance(title, str):
                        self._send_json(HTTPStatus.BAD_REQUEST, {"error": "title must be a string"})
                        return
                    if details is not None and not isinstance(details, str):
                        self._send_json(HTTPStatus.BAD_REQUEST, {"error": "details must be a string"})
                        return
                    if to_val is not None and (
                        not isinstance(to_val, list) or not all(isinstance(x, str) for x in to_val)
                    ):
                        self._send_json(HTTPStatus.BAD_REQUEST, {"error": "to must be a list of strings"})
                        return
                    item = self.server.brain.queue.edit(action_id, title=title, details=details, to=to_val)
                    self.server.brain.extractor.remember_title(item.title)
                else:
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": "unknown action operation"})
                    return
            except KeyError:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": f"unknown action #{action_id}"})
                return
            except PermissionError as exc:
                self._send_json(HTTPStatus.FORBIDDEN, {"error": str(exc)})
                return
            except ValueError as exc:
                self._send_json(HTTPStatus.CONFLICT, {"error": str(exc)})
                return
            note = ""
            if op == "approve" and item.kind == "jira" and item.state == "draft_ready":
                note = "No jira_command configured on brain; draft saved locally (use Copy Draft or configure jira_command)."
            resp_body: dict[str, Any] = {"action": item.to_dict()}
            if note:
                resp_body["note"] = note
            self._send_json(HTTPStatus.OK, resp_body)
            return

        self._send_json(HTTPStatus.NOT_FOUND, {"error": "not found"})

    def _handle_audio(self, qs: dict[str, list[str]]) -> None:
        source = (qs.get("source") or [""])[0].strip().lower()
        if source not in ("me", "room"):
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "source must be 'me' or 'room'"})
            return
        raw_t = (qs.get("t") or ["0"])[0]
        try:
            t_val = float(raw_t)
        except ValueError:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "invalid timestamp t"})
            return
        if not math.isfinite(t_val) or t_val < 0:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "timestamp t must be finite and non-negative"})
            return
        ptt_raw = (qs.get("ptt") or ["0"])[0].strip().lower()
        ptt = ptt_raw in ("1", "true", "yes")
        partial_raw = (qs.get("partial") or ["0"])[0].strip().lower()
        is_partial = partial_raw in ("1", "true", "yes")

        raw_len = self.headers.get("Content-Length")
        if raw_len is None:
            self._send_json(HTTPStatus.LENGTH_REQUIRED, {"error": "Content-Length required"})
            return
        try:
            content_len = int(raw_len)
        except ValueError:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "invalid Content-Length"})
            return
        if content_len < 0 or content_len > MAX_AUDIO_BYTES:
            self._send_json(
                HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"error": f"audio chunk exceeds {MAX_AUDIO_BYTES} bytes"}
            )
            return

        body = self.rfile.read(content_len) if content_len > 0 else b""
        chunk = Chunk(source=source, t_start=t_val, pcm16_mono_16k=body, ptt=ptt)  # type: ignore[arg-type]
        self.server.brain.enqueue_audio(chunk, partial=is_partial)
        self._send_json(HTTPStatus.ACCEPTED, {"queued": True})


class MeetingServer:
    """Lifecycle wrapper for the threaded meeting-mode brain HTTP server."""

    def __init__(
        self,
        config: MeetingConfig,
        *,
        token: str,
        brain: MeetingBrain | None = None,
        heartbeat_s: float = 15.0,
    ):
        self.host = validate_bind_host(config.host)
        self.token = validate_token(token)
        self.config = config
        self.brain = brain or MeetingBrain(config)
        self.heartbeat_s = float(heartbeat_s)
        self._httpd: _DualStackThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self._lock_held = False

    @property
    def port(self) -> int:
        if self._httpd is not None:
            return int(self._httpd.server_address[1])
        return self.config.port

    @property
    def base_url(self) -> str:
        host_fmt = f"[{self.host}]" if ":" in self.host else self.host
        return f"http://{host_fmt}:{self.port}"

    def start(self, *, background: bool = False) -> None:
        if self._httpd is not None:
            return
        MeetingLock.activate()
        self._lock_held = True
        try:
            self.brain.start_workers()
            self._httpd = _DualStackThreadingHTTPServer(
                (self.host, self.config.port),
                _MeetingRequestHandler,
                brain=self.brain,
                token=self.token,
                heartbeat_s=self.heartbeat_s,
            )
            if background:
                self._thread = threading.Thread(
                    target=self._httpd.serve_forever,
                    kwargs={"poll_interval": 0.2},
                    name="meeting-http-server",
                    daemon=True,
                )
                self._thread.start()
            else:
                self._httpd.serve_forever(poll_interval=0.2)
        except BaseException:
            self.stop()
            raise

    def stop(self) -> None:
        if self._httpd is not None:
            try:
                self._httpd.shutdown()
                self._httpd.server_close()
            finally:
                self._httpd = None
        if self._thread is not None:
            self._thread.join(timeout=5.0)
            self._thread = None
        self.brain.stop_workers()
        if self._lock_held:
            self._lock_held = False
            MeetingLock.release()

    def __enter__(self) -> MeetingServer:
        self.start(background=True)
        return self

    def __exit__(self, *args) -> None:
        self.stop()
