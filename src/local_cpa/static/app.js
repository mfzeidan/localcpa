(() => {
  "use strict";

  const tokenMeta = document.querySelector('meta[name="local-cpa-token"]');
  const SESSION_TOKEN = tokenMeta ? tokenMeta.content : "";

  const STATE = {
    activeSlug: "",
    activeTab: "firm",
    activeReport: "schedule-c",
    activeAdv: "calc",
    workspaces: [],
    workspaceDetail: null,
    queueData: null,
    visibleGroups: [],
    selectedGroupIdx: 0,
    expandedGroups: new Set(),
    routineCollapsed: true,
    receiptPreviewCache: {},
    calcMeta: {},
    chatHistory: [],
    pendingRuleGroup: null,
    pendingSplitTxn: null,
    pendingAskTxnIds: [],
    lastReconCheck: null,
    selectedCsvFile: null,
    onboardingDismissed: false,
    aiCalloutDismissed: false,
    llmReady: false,
    llmEndpoints: [],
    detectedModels: [],
  };

  function $(id) {
    return document.getElementById(id);
  }

  function esc(val) {
    return String(val == null ? "" : val).replace(/[&<>"']/g, (m) => ({
      "&": "&amp;",
      "<": "&lt;",
      ">": "&gt;",
      '"': "&quot;",
      "'": "&#39;",
    }[m]));
  }

  function formatInlineMd(raw) {
    const parts = String(raw == null ? "" : raw).split(/(`[^`\n]+`)/g);
    return parts
      .map((part) => {
        if (part.length >= 2 && part.startsWith("`") && part.endsWith("`")) {
          return '<code class="md-code">' + esc(part.slice(1, -1)) + "</code>";
        }
        let s = esc(part);
        s = s.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
        s = s.replace(/__([^_]+)__/g, "<strong>$1</strong>");
        s = s.replace(/(^|[^*])\*([^*\n]+)\*/g, "$1<em>$2</em>");
        return s;
      })
      .join("");
  }

  function renderMarkdownSafe(rawMd) {
    const lines = String(rawMd == null ? "" : rawMd).replace(/\r\n/g, "\n").split("\n");
    const out = [];
    const listStack = [];
    let paraLines = [];
    let quoteLines = [];
    let inFence = false;
    let fenceLines = [];

    function flushPara() {
      if (!paraLines.length) return;
      out.push("<p>" + paraLines.map(formatInlineMd).join("<br />") + "</p>");
      paraLines = [];
    }

    function flushQuote() {
      if (!quoteLines.length) return;
      out.push('<blockquote class="md-quote">' + quoteLines.map(formatInlineMd).join("<br />") + "</blockquote>");
      quoteLines = [];
    }

    function closeListsAbove(targetIndent) {
      while (listStack.length > 0 && listStack[listStack.length - 1].indent > targetIndent) {
        const top = listStack.pop();
        if (top.liOpen) out.push("</li>");
        out.push("</" + top.type + ">");
      }
    }

    function flushAll() {
      flushPara();
      flushQuote();
      closeListsAbove(-1);
    }

    function splitTableRow(rowStr) {
      let s = rowStr.trim();
      if (s.startsWith("|")) s = s.slice(1);
      if (s.endsWith("|")) s = s.slice(0, -1);
      return s.split("|").map((c) => c.trim());
    }

    for (let i = 0; i < lines.length; i += 1) {
      const line = lines[i];

      if (/^\s*```/.test(line)) {
        if (inFence) {
          out.push('<pre class="code-out"><code>' + esc(fenceLines.join("\n")) + "</code></pre>");
          fenceLines = [];
          inFence = false;
        } else {
          flushAll();
          inFence = true;
          fenceLines = [];
        }
        continue;
      }

      if (inFence) {
        fenceLines.push(line);
        continue;
      }

      if (!line.trim()) {
        flushAll();
        continue;
      }

      // Markdown pipe table (header + separator row)
      if (
        line.includes("|") &&
        i + 1 < lines.length &&
        /^\s*\|?[\s:-]+\|[\s|:-]*$/.test(lines[i + 1])
      ) {
        flushAll();
        const headers = splitTableRow(line);
        i += 2;
        const bodyRows = [];
        while (i < lines.length && lines[i].trim() && lines[i].includes("|")) {
          bodyRows.push(splitTableRow(lines[i]));
          i += 1;
        }
        i -= 1;
        let tbl = '<div class="md-table-wrap"><table class="md-table"><thead><tr>';
        headers.forEach((h) => { tbl += "<th>" + formatInlineMd(h) + "</th>"; });
        tbl += "</tr></thead><tbody>";
        bodyRows.forEach((r) => {
          tbl += "<tr>";
          headers.forEach((_, idx) => { tbl += "<td>" + formatInlineMd(r[idx] || "") + "</td>"; });
          tbl += "</tr>";
        });
        tbl += "</tbody></table></div>";
        out.push(tbl);
        continue;
      }

      // Horizontal rule
      if (/^\s*(?:---+|\*\*\*+|___+)\s*$/.test(line)) {
        flushAll();
        out.push('<hr class="divider" />');
        continue;
      }

      // Headings
      const mHead = /^\s*(#{1,6})\s+(.+?)\s*$/.exec(line);
      if (mHead) {
        flushAll();
        const lvl = mHead[1].length;
        const tag = lvl <= 2 ? "h3" : lvl === 3 ? "h4" : "h5";
        out.push("<" + tag + ' class="md-h">' + formatInlineMd(mHead[2]) + "</" + tag + ">");
        continue;
      }

      // Blockquotes
      const mQuote = /^\s*>\s?(.*)$/.exec(line);
      if (mQuote) {
        flushPara();
        closeListsAbove(-1);
        quoteLines.push(mQuote[1]);
        continue;
      }
      flushQuote();

      // Unordered & ordered lists (supports nested 2/4-space sub-lists)
      const mList = /^(\s*)([-*+]|\d+\.)\s+(.+)$/.exec(line);
      if (mList) {
        flushPara();
        const indent = mList[1].replace(/\t/g, "  ").length;
        const listType = /^\d+\./.test(mList[2]) ? "ol" : "ul";
        const itemHtml = formatInlineMd(mList[3]);

        if (!listStack.length) {
          listStack.push({ type: listType, indent, liOpen: true });
          out.push("<" + listType + "><li>" + itemHtml);
        } else {
          const top = listStack[listStack.length - 1];
          if (indent > top.indent) {
            listStack.push({ type: listType, indent, liOpen: true });
            out.push("<" + listType + "><li>" + itemHtml);
          } else {
            closeListsAbove(indent);
            const cur = listStack[listStack.length - 1];
            if (!cur) {
              listStack.push({ type: listType, indent, liOpen: true });
              out.push("<" + listType + "><li>" + itemHtml);
            } else if (cur.type !== listType) {
              if (cur.liOpen) out.push("</li>");
              out.push("</" + cur.type + ">");
              listStack.pop();
              listStack.push({ type: listType, indent, liOpen: true });
              out.push("<" + listType + "><li>" + itemHtml);
            } else {
              if (cur.liOpen) out.push("</li>");
              cur.liOpen = true;
              out.push("<li>" + itemHtml);
            }
          }
        }
        continue;
      }

      closeListsAbove(-1);
      paraLines.push(line);
    }

    if (inFence) {
      out.push('<pre class="code-out"><code>' + esc(fenceLines.join("\n")) + "</code></pre>");
    }
    flushAll();
    return '<div class="md-prose">' + out.join("") + "</div>";
  }

  function fmtCents(cents) {
    const n = Number(cents || 0);
    const neg = n < 0;
    const abs = Math.abs(Math.trunc(n));
    const dollars = Math.floor(abs / 100);
    const rem = String(abs % 100).padStart(2, "0");
    return (neg ? "-$" : "$") + dollars.toLocaleString("en-US") + "." + rem;
  }

  function parseDollarsToCents(raw) {
    const cleaned = String(raw == null ? "" : raw).replace(/[$,\s]/g, "");
    if (!cleaned) return null;
    const m = /^([+-]?)(\d+)(?:\.(\d{1,2}))?$/.exec(cleaned);
    if (!m) {
      throw new Error("Invalid dollar amount: " + raw + " (use e.g. 1234.56 or -45.00)");
    }
    const sign = m[1] === "-" ? -1 : 1;
    const whole = parseInt(m[2], 10);
    const frac = parseInt((m[3] || "").padEnd(2, "0"), 10);
    return sign * (whole * 100 + frac);
  }

  function showBanner(msg, kind = "info") {
    ["global-banner", "agent-banner"].forEach((id) => {
      const el = $(id);
      if (!el) return;
      el.className = "banner banner-" + kind + (id === "agent-banner" ? " mb-10" : "");
      el.textContent = msg;
      el.classList.remove("hidden");
    });
  }

  function hideBanner() {
    ["global-banner", "agent-banner"].forEach((id) => {
      const el = $(id);
      if (el) el.classList.add("hidden");
    });
  }

  function setInlineError(id, msg) {
    const el = $(id);
    if (!el) return;
    if (!msg) {
      el.textContent = "";
      el.classList.add("hidden");
    } else {
      el.textContent = msg;
      el.classList.remove("hidden");
    }
  }

  function openModal(id) {
    const el = $(id);
    if (el) el.classList.remove("hidden");
  }

  function closeModal(id) {
    const el = $(id);
    if (el) el.classList.add("hidden");
  }

  function anyModalOpen() {
    return Boolean(document.querySelector(".modal-backdrop:not(.hidden)"));
  }

  async function api(path, body) {
    const headers = { "X-LocalCPA-Token": SESSION_TOKEN };
    const opts = { headers };
    if (body !== undefined) {
      opts.method = "POST";
      headers["Content-Type"] = "application/json";
      opts.body = JSON.stringify(body);
    }
    const resp = await fetch(path, opts);
    const data = await resp.json();
    if (!resp.ok) {
      throw new Error(data.error || "HTTP " + resp.status);
    }
    return data;
  }

  function blobToBase64(blob) {
    return new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => {
        const res = String(reader.result || "");
        const commaIdx = res.indexOf(",");
        resolve(commaIdx >= 0 ? res.slice(commaIdx + 1) : res);
      };
      reader.onerror = () => reject(new Error("Failed to encode file for native save dialog"));
      reader.readAsDataURL(blob);
    });
  }

  async function saveBlobFile(blob, filename) {
    const safeName = filename || "localcpa_export.bin";
    const nativeApi = window.pywebview && window.pywebview.api;
    if (nativeApi && typeof nativeApi.save_base64_file === "function") {
      const b64 = await blobToBase64(blob);
      const res = await nativeApi.save_base64_file(safeName, b64, SESSION_TOKEN);
      if (res && res.ok === false) {
        throw new Error(res.error || "Native save dialog failed");
      }
      if (res && res.saved) {
        showBanner("Saved " + (res.filename || safeName) + (res.path ? " to " + res.path : "") + ".", "ok");
      }
      return res;
    }
    const objUrl = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = objUrl;
    a.download = safeName;
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(objUrl), 5000);
    return { ok: true, saved: true, filename: safeName };
  }

  async function copyTextToClipboard(text) {
    if (navigator.clipboard && typeof navigator.clipboard.writeText === "function") {
      try {
        await navigator.clipboard.writeText(text);
        return true;
      } catch (_e) {
        // WKWebView on http://127.0.0.1 may block async clipboard API; try execCommand fallback
      }
    }
    try {
      const ta = document.createElement("textarea");
      ta.value = text;
      ta.setAttribute("readonly", "readonly");
      ta.className = "sr-only";
      document.body.appendChild(ta);
      ta.select();
      const ok = document.execCommand("copy");
      ta.remove();
      return Boolean(ok);
    } catch (_e) {
      return false;
    }
  }

  function sourceBadge(src) {
    const map = {
      guardrail: ["Guardrail", "badge-warn"],
      firm_rule: ["Firm Rule", "badge-ok"],
      client_rule: ["Client Rule", "badge-ok"],
      merchant_pack: ["Merchant Pack", "badge-info"],
      history: ["History", "badge-ok"],
      llm: ["Local LLM", "badge-purple"],
      manual: ["Manual", "badge-muted"],
      none: ["Uncovered", "badge-muted"],
    };
    const pair = map[src] || [src || "None", "badge-muted"];
    return '<span class="' + pair[1] + '">' + esc(pair[0]) + "</span>";
  }

  function statusBadge(st) {
    const map = {
      needs_review: ["Needs Review", "badge-warn"],
      ready: ["Ready", "badge-info"],
      ask_client: ["Ask Client", "badge-err"],
      posted: ["Posted", "badge-ok"],
      excluded_dup: ["Excluded Dup", "badge-muted"],
    };
    const pair = map[st] || [st, "badge-muted"];
    return '<span class="' + pair[1] + '">' + esc(pair[0]) + "</span>";
  }

  function accountOptionsHtml(selectedCode) {
    const accts = (STATE.workspaceDetail && STATE.workspaceDetail.accounts) || [];
    let html = '<option value="">-- Select GL Account --</option>';
    accts.forEach((a) => {
      const sel = a.code === selectedCode ? " selected" : "";
      const tag = a.tax_line && a.tax_line !== "NONE_balance_sheet" ? " [" + a.tax_line + "]" : "";
      html += '<option value="' + esc(a.code) + '"' + sel + ">" + esc(a.code + " · " + a.name + tag) + "</option>";
    });
    return html;
  }

  function switchTab(tabName) {
    STATE.activeTab = tabName;
    document.querySelectorAll(".nav-btn").forEach((b) => {
      b.classList.toggle("active", b.dataset.tab === tabName);
    });
    document.querySelectorAll(".panel").forEach((p) => {
      p.classList.toggle("active", p.id === "tab-" + tabName);
    });

    if (tabName === "firm") loadFirmOverview();
    if (tabName === "review" && STATE.activeSlug) loadReviewTab();
    if (tabName === "reconcile" && STATE.activeSlug) loadReconcileTab();
    if (tabName === "reports" && STATE.activeSlug) runActiveReport();
    if (tabName === "tax" && STATE.activeSlug) loadTaxTab();
    if (tabName === "ask") detectLlms();
    if (tabName === "advanced") {
      if (STATE.activeAdv === "ledger") refreshAdvLedger();
      if (STATE.activeAdv === "rag") loadRagStats();
    }
  }

  function updateClientVisibility() {
    const hasClient = Boolean(STATE.activeSlug);
    const agEmpty = $("agent-empty-state");
    const agBody = $("agent-active-body");
    if (agEmpty) agEmpty.classList.toggle("hidden", hasClient);
    if (agBody) agBody.classList.toggle("hidden", !hasClient);
    $("active-client-home").classList.toggle("hidden", !hasClient);
    $("review-no-client").classList.toggle("hidden", hasClient);
    $("review-workspace-content").classList.toggle("hidden", !hasClient);
    $("reconcile-no-client").classList.toggle("hidden", hasClient);
    $("reconcile-workspace-content").classList.toggle("hidden", !hasClient);
    $("reports-no-client").classList.toggle("hidden", hasClient);
    $("reports-workspace-content").classList.toggle("hidden", !hasClient);
    $("tax-no-client").classList.toggle("hidden", hasClient);
    $("tax-workspace-content").classList.toggle("hidden", !hasClient);

    const scopeBadge = $("ask-scope-badge");
    if (scopeBadge) {
      if (hasClient) {
        scopeBadge.className = "badge-ok";
        scopeBadge.textContent = "Scope: 8-Tool Read-Only SMB Ask (" + STATE.activeSlug + ")";
      } else {
        scopeBadge.className = "badge-info";
        scopeBadge.textContent = "Scope: Institutional / Firm View (click a demo chip to auto-load Apex Plumbing)";
      }
    }
  }

  async function selectWorkspace(slug) {
    STATE.activeSlug = slug || "";
    try {
      sessionStorage.setItem("local_cpa_active_slug", STATE.activeSlug);
    } catch (_e) {
      // Ignore storage errors in strict browser modes
    }
    STATE.workspaceDetail = null;
    STATE.queueData = null;
    STATE.expandedGroups.clear();
    STATE.selectedGroupIdx = 0;
    $("client-switcher").value = STATE.activeSlug;
    updateClientVisibility();

    const chainPill = $("pill-chain-status");
    if (!STATE.activeSlug) {
      chainPill.className = "pill pill-neutral";
      chainPill.textContent = "Firm View";
      await loadFirmOverview();
      return;
    }

    try {
      const detail = await api("/api/smb/workspace?slug=" + encodeURIComponent(STATE.activeSlug));
      STATE.workspaceDetail = detail;
      const c = detail.chain || {};
      if (c.valid) {
        chainPill.className = "pill pill-ok";
        chainPill.textContent = "Chain Verified (" + c.entries_verified + " JEs)";
      } else {
        chainPill.className = "pill pill-err";
        chainPill.textContent = "Chain Error";
      }

      const ty = String((detail.workspace && detail.workspace.tax_year) || 2026);
      $("report-year").value = ty;
      $("report-start").value = ty + "-01-01";
      $("report-end").value = ty + "-12-31";
      $("tax-1099-year").value = ty === "2025" ? "2025" : "2026";
      $("packet-year").value = ty === "2025" ? "2025" : "2026";
      $("lock-through").value = ty + "-12-31";

      populateWorkspaceSelects();
      renderActiveClientHome();

      if (STATE.activeTab === "review") await loadReviewTab();
      if (STATE.activeTab === "reconcile") await loadReconcileTab();
      if (STATE.activeTab === "reports") await runActiveReport();
      if (STATE.activeTab === "tax") await loadTaxTab();
      await refreshAgentWorkspace();
    } catch (err) {
      showBanner("Failed to load workspace: " + err.message, "err");
    }
  }

  function populateWorkspaceSelects() {
    const detail = STATE.workspaceDetail;
    if (!detail) return;

    const acctHtml = accountOptionsHtml("");
    $("active-account-picker").innerHTML = acctHtml;
    $("rule-account").innerHTML = acctHtml;

    const bankAccts = detail.bank_accounts || [];
    const baOpts = bankAccts.length
      ? bankAccts.map((b) => '<option value="' + esc(b.id) + '">' + esc(b.account_code + " · " + b.account_name + (b.last4 ? " (••" + b.last4 + ")" : "") + " [" + b.kind + "]") + "</option>").join("")
      : '<option value="">-- Add a Bank / Card Account First --</option>';

    $("csv-bank-account").innerHTML = baOpts;
    $("recon-account").innerHTML = baOpts;
    $("queue-acct-filter").innerHTML = '<option value="">All Accounts</option>' + (bankAccts.length ? baOpts : "");

    // Bank accounts list card
    if (!bankAccts.length) {
      $("bank-accounts-list").innerHTML = '<p class="hint">No bank or credit-card accounts added yet. Click "+ Add Account" to configure checking/card CSV sign conventions and opening balances.</p>';
    } else {
      let html = "<table><thead><tr><th>GL</th><th>Account</th><th>Kind</th><th>Sign</th></tr></thead><tbody>";
      bankAccts.forEach((b) => {
        html += "<tr><td><code>" + esc(b.account_code) + "</code></td><td>" +
          esc(b.account_name) + (b.institution ? " <span class=\"hint\">(" + esc(b.institution) + (b.last4 ? " ••" + esc(b.last4) : "") + ")</span>" : "") +
          "</td><td>" + esc(b.kind) + "</td><td><code>" + esc(b.sign_convention) + "</code></td></tr>";
      });
      html += "</tbody></table>";
      $("bank-accounts-list").innerHTML = html;
    }

    // Populate recon batches dropdown
    const batches = detail.batches || [];
    let batchHtml = '<option value="">Manual Period Entry</option>';
    batches.forEach((b) => {
      batchHtml += '<option value="' + esc(b.id) + '" data-ba="' + esc(b.bank_account_id) +
        '" data-start="' + esc(b.period_start) + '" data-end="' + esc(b.period_end) +
        '" data-open="' + esc(b.opening_cents == null ? "" : b.opening_cents) +
        '" data-close="' + esc(b.closing_cents == null ? "" : b.closing_cents) + '">' +
        esc("Batch #" + b.id + " · " + b.period_start + " → " + b.period_end + " (" + b.row_count + " rows)") +
        "</option>";
    });
    $("recon-batch").innerHTML = batchHtml;

    // Populate Tax Profile fields
    const tp = detail.tax_profile || {};
    $("tp-status").value = tp.filing_status || (detail.workspace && detail.workspace.filing_status) || "single";
    $("tp-prior-tax").value = ((Number(tp.prior_year_tax_cents || 0)) / 100).toFixed(2);
    $("tp-prior-agi").value = ((Number(tp.prior_year_agi_cents || 0)) / 100).toFixed(2);
    $("tp-w2").value = ((Number(tp.w2_wages_cents || 0)) / 100).toFixed(2);
    $("tp-sstb").checked = Boolean(tp.is_sstb);
  }

  // ==================== TAB 1: FIRM / HOME ====================

  async function loadFirmOverview() {
    try {
      const data = await api("/api/smb/firm-overview");
      STATE.workspaces = data.clients || [];

      const sw = $("client-switcher");
      const current = STATE.activeSlug;
      sw.innerHTML = '<option value="">All Clients — Firm Dashboard</option>' +
        STATE.workspaces.map((c) => '<option value="' + esc(c.slug) + '">' + esc(c.display_name + " (" + c.slug + " · TY" + c.tax_year + ")") + "</option>").join("");
      sw.value = current;

      $("kpi-clients").textContent = String(data.client_count || 0);
      const t = data.totals || {};
      $("kpi-needs-review").textContent = String(t.needs_review_count || 0);
      $("kpi-ready").textContent = String(t.ready_unposted_count || 0);
      $("kpi-ask").textContent = String(t.ask_client_count || 0);
      $("kpi-unrecon").textContent = String(t.unreconciled_batches_count || 0);
      $("kpi-w9").textContent = String(t.missing_w9_1099_count || 0);

      if (!STATE.workspaces.length) {
        $("firm-clients-table").innerHTML =
          '<div class="empty-state"><p class="hint">No client workspaces created yet. Load the 1-click 12-month sample client or create a new Schedule C workspace.</p>' +
          '<div class="btn-row btn-row-center mt-10"><button type="button" class="btn btn-accent-sm" data-action="seed-demo">Load Sample Client (Apex Plumbing Demo)</button></div></div>';
      } else {
        let html = "<table><thead><tr><th>Client</th><th>Tax Year</th><th class=\"num\">Needs Review</th><th class=\"num\">Ready</th><th class=\"num\">Ask Client</th><th class=\"num\">Unreconciled</th><th class=\"num\">Missing W-9</th><th>Lock</th><th>Hash Chain</th></tr></thead><tbody>";
        STATE.workspaces.forEach((c) => {
          const lockLabel = c.active_period_lock
            ? '<span class="badge-info">' + esc(c.active_period_lock.event_type + " " + c.active_period_lock.lock_through_date) + "</span>"
            : '<span class="badge-muted">Open</span>';
          const chainLabel = c.chain_valid
            ? '<span class="badge-ok">Verified (' + esc(c.entries_verified) + ")</span>"
            : '<span class="badge-err">Invalid</span>';
          html += '<tr class="clickable-row" data-select-slug="' + esc(c.slug) + '">' +
            "<td><strong>" + esc(c.display_name) + "</strong><div class=\"reason-sub\">" + esc(c.slug) + "</div></td>" +
            "<td>" + esc(c.tax_year) + "</td>" +
            '<td class="num">' + esc(c.needs_review_count) + "</td>" +
            '<td class="num">' + esc(c.ready_unposted_count) + "</td>" +
            '<td class="num">' + esc(c.ask_client_count) + "</td>" +
            '<td class="num">' + esc(c.unreconciled_batches_count) + "</td>" +
            '<td class="num">' + esc(c.missing_w9_1099_count) + "</td>" +
            "<td>" + lockLabel + "</td>" +
            "<td>" + chainLabel + "</td></tr>";
        });
        html += "</tbody></table>";
        $("firm-clients-table").innerHTML = html;
      }

      if (STATE.activeSlug) {
        renderActiveClientHome();
      }
    } catch (err) {
      showBanner("Firm overview failed: " + err.message, "err");
    }
  }

  function renderActiveClientHome() {
    const detail = STATE.workspaceDetail;
    if (!detail) return;
    const ws = detail.workspace;
    const firmRow = STATE.workspaces.find((c) => c.slug === ws.slug) || {};
    const chain = detail.chain || {};
    const batches = detail.batches || [];

    const checkHtml =
      "<p><strong>" + esc(ws.display_name) + "</strong> · <code>" + esc(ws.slug) + "</code> · TY" + esc(ws.tax_year) + " · " + esc(ws.filing_status.toUpperCase()) + "</p>" +
      "<table><tbody>" +
      "<tr><td>Bank / Card Accounts Configured</td><td class=\"num\">" + esc((detail.bank_accounts || []).length) + "</td></tr>" +
      "<tr><td>Imported Statements</td><td class=\"num\">" + esc(batches.length) + "</td></tr>" +
      "<tr><td>Transactions Needing Review</td><td class=\"num\">" + esc(firmRow.needs_review_count ?? 0) + "</td></tr>" +
      "<tr><td>Transactions Ready to Post</td><td class=\"num\">" + esc(firmRow.ready_unposted_count ?? 0) + "</td></tr>" +
      "<tr><td>Open Ask-Client Items</td><td class=\"num\">" + esc(firmRow.ask_client_count ?? 0) + "</td></tr>" +
      "<tr><td>Unreconciled Statement Batches</td><td class=\"num\">" + esc(firmRow.unreconciled_batches_count ?? 0) + "</td></tr>" +
      "<tr><td>1099 Vendors Missing W-9</td><td class=\"num\">" + esc(firmRow.missing_w9_1099_count ?? 0) + "</td></tr>" +
      "<tr><td>Ledger Hash Chain Head</td><td class=\"num\"><code>" + esc(String(chain.head_hash || "GENESIS").slice(0, 16)) + "</code></td></tr>" +
      "</tbody></table>";
    $("client-checklist-body").innerHTML = checkHtml;

    const lk = detail.active_lock;
    $("client-lock-status").innerHTML = lk
      ? '<span class="badge-info">Active: ' + esc(lk.event_type) + " through " + esc(lk.lock_through_date) + "</span> <span class=\"hint\">" + esc(lk.reason) + "</span>"
      : '<span class="badge-muted">No period lock recorded (all dates open).</span>';
  }

  // ==================== TAB 2: STATEMENTS & REVIEW ====================

  async function loadReviewTab() {
    if (!STATE.activeSlug) return;
    setInlineError("queue-action-error", "");
    try {
      const st = $("queue-status-filter").value;
      const ba = $("queue-acct-filter").value;
      let url = "/api/smb/review-queue?slug=" + encodeURIComponent(STATE.activeSlug);
      if (st && st !== "all") url += "&status=" + encodeURIComponent(st);
      if (ba) url += "&bank_account_id=" + encodeURIComponent(ba);
      const data = await api(url);
      STATE.queueData = data;
      renderReviewQueue();
      if (typeof loadReceiptsAndMatches === "function") {
        await loadReceiptsAndMatches();
      }
    } catch (err) {
      setInlineError("queue-action-error", "Failed to load review queue: " + err.message);
    }
  }

  function exceptionBucketBadge(bucket) {
    if (bucket === "guardrail_block") return '<span class="badge-err">Guardrail</span>';
    if (bucket === "category_drift") return '<span class="badge-warn">Category Drift</span>';
    if (bucket === "low_confidence") return '<span class="badge-purple">Low Confidence</span>';
    if (bucket === "uncategorized") return '<span class="badge-muted">Uncategorized</span>';
    return '<span class="badge-ok">Routine Match</span>';
  }

  async function loadReceiptDataUrl(receiptId) {
    if (!STATE.activeSlug || !receiptId) return null;
    const cacheKey = STATE.activeSlug + "|" + receiptId;
    if (STATE.receiptPreviewCache[cacheKey]) {
      return STATE.receiptPreviewCache[cacheKey];
    }
    const url = "/api/smb/receipts/file?slug=" + encodeURIComponent(STATE.activeSlug) + "&receipt_id=" + encodeURIComponent(receiptId);
    const resp = await fetch(url, {
      headers: { "X-LocalCPA-Token": SESSION_TOKEN },
    });
    if (!resp.ok) return null;
    const blob = await resp.blob();
    const dataUrl = await new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => resolve(String(reader.result || ""));
      reader.onerror = () => reject(new Error("Failed to read receipt preview"));
      reader.readAsDataURL(blob);
    });
    STATE.receiptPreviewCache[cacheKey] = dataUrl;
    return dataUrl;
  }

  async function openReceiptFile(receiptId, filename) {
    if (!STATE.activeSlug || !receiptId) return;
    try {
      const url = "/api/smb/receipts/file?slug=" + encodeURIComponent(STATE.activeSlug) + "&receipt_id=" + encodeURIComponent(receiptId);
      const resp = await fetch(url, {
        headers: { "X-LocalCPA-Token": SESSION_TOKEN },
      });
      if (!resp.ok) {
        throw new Error("Could not load receipt file (" + resp.status + ")");
      }
      const blob = await resp.blob();
      await saveBlobFile(blob, filename || ("receipt_" + receiptId));
    } catch (err) {
      setInlineError("queue-action-error", err.message);
    }
  }

  function renderEvidencePane() {
    const pane = $("review-evidence-pane");
    if (!pane) return;
    const g = getSelectedGroup();
    if (!g) {
      pane.innerHTML =
        '<div class="evidence-pane-head"><div><div class="evidence-pane-title">Side-by-Side Evidence</div>' +
        '<div class="hint">Select any payee group to inspect raw bank memos, source citations, drift history, and attached receipts.</div></div></div>';
      return;
    }

    const acctLabel = g.suggested_account_code
      ? (g.suggested_account_code + (g.suggested_account_name ? " " + g.suggested_account_name : ""))
      : "Uncategorized";
    const ev = g.evidence || {};
    const receipts = ev.receipts || [];
    const txns = g.transactions || [];

    let html =
      '<div class="evidence-pane-head">' +
      '<div><div class="evidence-pane-title">' + esc(g.norm_payee) + "</div>" +
      '<div class="hint">' + esc(g.txn_count) + " txn(s) · Net <strong>" + esc(fmtCents(g.net_cents)) + "</strong> · Suggested: <code>" + esc(acctLabel) + "</code></div></div>" +
      "<div>" + exceptionBucketBadge(g.exception_bucket) + "</div>" +
      "</div>";

    if (g.category_drift && g.drift_summary) {
      html += '<div class="drift-banner">⚠ Category Drift: ' + esc(g.drift_summary) + "</div>";
    }

    if ((g.guardrail_flags && g.guardrail_flags.length) || g.has_de_minimis_flag || g.status === "ask_client") {
      html += '<div class="evidence-section"><div class="evidence-section-label">Guardrails &amp; Flags</div><div class="btn-row">';
      if (g.status === "ask_client") html += '<span class="badge-err">Awaiting Client Answer</span>';
      if (g.has_de_minimis_flag) html += '<span class="badge-warn">&ge;$2,500 De Minimis Review</span>';
      (g.guardrail_flags || []).forEach((fl) => {
        html += '<span class="badge-warn">' + esc(fl) + "</span>";
      });
      html += "</div></div>";
    }

    html += '<div class="evidence-section"><div class="evidence-section-label">Raw Bank Memo &amp; Source Lineage</div>';
    const shownTxns = txns.slice(0, 5);
    shownTxns.forEach((t) => {
      const tev = t.evidence || {};
      const cit = tev.source_citation || "";
      html +=
        '<div class="evidence-txn-card">' +
        '<div class="evidence-txn-meta"><span>#' + esc(t.bank_txn_id) + " · " + esc(t.txn_date) + " · <code>" + esc(t.bank_account_code) + "</code></span><strong>" + esc(fmtCents(t.signed_cents)) + "</strong></div>" +
        '<div class="evidence-memo">' + esc(tev.raw_memo || t.raw_description || "") + "</div>" +
        (cit ? '<div class="evidence-citation" title="Source lineage citation">' + esc(cit) + "</div>" : "") +
        (t.client_question ? '<div class="reason-sub">Client Q: ' + esc(t.client_question) + "</div>" : "") +
        (t.client_answer ? '<div class="reason-sub">Client A: ' + esc(t.client_answer) + "</div>" : "") +
        "</div>";
    });
    if (txns.length > shownTxns.length) {
      html += '<div class="hint">+ ' + esc(txns.length - shownTxns.length) + " more transaction(s) in this group (expand row to view all).</div>";
    }
    html += "</div>";

    html += '<div class="evidence-section"><div class="evidence-section-label">Attached Receipts (' + esc(receipts.length) + ")</div>";
    if (!receipts.length) {
      html += '<div class="hint">No receipts attached to this group yet.</div>';
    } else {
      receipts.forEach((rc) => {
        const isImg = rc.mime_type === "image/png" || rc.mime_type === "image/jpeg";
        const amtTxt = rc.amount_cents != null ? fmtCents(rc.amount_cents) : "—";
        html +=
          '<div class="receipt-evidence-card">' +
          '<div class="evidence-txn-meta"><strong>' + esc(rc.filename) + "</strong><span>" + esc(amtTxt) + "</span></div>" +
          '<div class="hint">' + esc(rc.mime_type || "file") +
          (rc.receipt_date ? " · " + esc(rc.receipt_date) : "") +
          (rc.vendor_hint ? " · " + esc(rc.vendor_hint) : "") + "</div>" +
          (rc.note ? '<div class="reason-sub">' + esc(rc.note) + "</div>" : "") +
          (isImg ? '<img class="receipt-thumb hidden" data-receipt-preview-id="' + esc(rc.receipt_id) + '" alt="' + esc(rc.filename) + '" />' : "") +
          '<div class="mt-10"><button type="button" class="btn btn-sec btn-xs" data-action="open-receipt-file" data-receipt-id="' + esc(rc.receipt_id) + '" data-receipt-filename="' + esc(rc.filename) + '">Open / Download</button></div>' +
          "</div>";
      });
    }
    html += "</div>";

    pane.innerHTML = html;

    // Hydrate inline image previews via authenticated fetch -> data: URL (CSP-safe)
    pane.querySelectorAll("img[data-receipt-preview-id]").forEach((img) => {
      const rid = img.getAttribute("data-receipt-preview-id");
      loadReceiptDataUrl(rid).then((dataUrl) => {
        if (dataUrl && img.isConnected) {
          img.src = dataUrl;
          img.classList.remove("hidden");
        }
      }).catch(() => {});
    });
  }

  function renderGroupTableHtml(entries) {
    let html = "<table><thead><tr><th>Payee Group</th><th>Priority</th><th class=\"num\">Txns</th><th class=\"num\">Net Amount</th><th>Suggested GL</th><th>Provenance &amp; Guardrails</th><th>Status</th><th>Actions</th></tr></thead><tbody>";

    entries.forEach(({ group: g, idx }) => {
      const key = g.norm_payee + "|" + g.status;
      const isSel = idx === STATE.selectedGroupIdx;
      const isExp = STATE.expandedGroups.has(key);
      const arrow = isExp ? "▾" : "▸";
      const hasRepeat = (g.transactions || []).some((t) => t.within_batch_repeat);
      const confTxt = g.confidence != null ? " · " + Math.round(Number(g.confidence) * 100) + "%" : "";
      const rcCount = ((g.evidence && g.evidence.receipts) || []).length;

      let flagsHtml = "";
      if (g.has_prior_month_drift) {
        flagsHtml += ' <span class="badge-warn">Drift vs Prior (' + esc(g.drift_prior_account || g.prior_posted_account_code || "?") + ")</span>";
      }
      if (g.has_de_minimis_flag) {
        flagsHtml += ' <span class="badge-warn">$2,500 De Minimis</span>';
      }
      if (hasRepeat) {
        flagsHtml += ' <span class="badge-info">Repeat Charge</span>';
      }
      if (g.paired_count > 0) {
        flagsHtml += ' <span class="badge-ok">Paired XFER (' + esc(g.paired_count) + ")</span>";
      }
      if (rcCount > 0) {
        flagsHtml += ' <span class="badge-info">Receipt (' + esc(rcCount) + ")</span>";
      }
      (g.guardrail_flags || []).forEach((fl) => {
        flagsHtml += ' <span class="badge-warn">' + esc(fl) + "</span>";
      });

      const canAct = g.status !== "posted";
      html += '<tr class="group-row' + (isSel ? " selected" : "") + '" data-group-idx="' + idx + '">' +
        '<td><button type="button" class="btn btn-sec btn-xs" data-action="toggle-expand" data-group-idx="' + idx + '">' + arrow + "</button> <strong>" + esc(g.norm_payee) + "</strong></td>" +
        "<td>" + exceptionBucketBadge(g.exception_bucket) + "</td>" +
        '<td class="num">' + esc(g.txn_count) + "</td>" +
        '<td class="num">' + esc(fmtCents(g.net_cents)) + "</td>" +
        "<td><code>" + esc(g.suggested_account_code || "—") + "</code></td>" +
        "<td>" + sourceBadge(g.suggestion_source) + '<span class="hint">' + esc(confTxt) + "</span>" + flagsHtml +
        (g.category_drift && g.drift_summary ? '<div class="reason-sub">' + esc(g.drift_summary) + "</div>" : "") +
        (g.reason ? '<div class="reason-sub">' + esc(g.reason) + "</div>" : "") + "</td>" +
        "<td>" + statusBadge(g.status) + "</td>" +
        '<td><div class="btn-row">' +
        (canAct
          ? '<button type="button" class="btn btn-primary btn-xs" data-action="approve-group" data-group-idx="' + idx + '">Approve</button>' +
            '<button type="button" class="btn btn-sec btn-xs" data-action="rule-group" data-group-idx="' + idx + '">+Rule</button>' +
            '<button type="button" class="btn btn-sec btn-xs" data-action="draw-group" data-group-idx="' + idx + '">Draw</button>' +
            '<button type="button" class="btn btn-sec btn-xs" data-action="xfer-group" data-group-idx="' + idx + '">Xfer</button>' +
            '<button type="button" class="btn btn-sec btn-xs" data-action="split-group" data-group-idx="' + idx + '">Split</button>' +
            '<button type="button" class="btn btn-sec btn-xs" data-action="ask-group" data-group-idx="' + idx + '">Ask</button>'
          : '<span class="hint">Posted</span>') +
        "</div></td></tr>";

      if (isExp) {
        html += '<tr class="detail-row"><td colspan="8"><table class="detail-table"><thead><tr><th>ID</th><th>Date</th><th>Acct</th><th>Raw Statement Description</th><th class="num">Amount</th><th>Flags / Notes</th><th>Row Actions</th></tr></thead><tbody>';
        (g.transactions || []).forEach((t) => {
          let rowFlags = "";
          if (t.category_drift || t.prior_month_drift) rowFlags += ' <span class="badge-warn">Drift vs ' + esc(t.drift_prior_account || t.prior_posted_account_code || "?") + "</span>";
          if (t.de_minimis_flag) rowFlags += ' <span class="badge-warn">&ge;$2,500</span>';
          if (t.within_batch_repeat) rowFlags += ' <span class="badge-info">Repeat #' + esc(t.duplicate_ordinal) + "</span>";
          if (t.paired_bank_txn_id) rowFlags += ' <span class="badge-ok">Paired #' + esc(t.paired_bank_txn_id) + "</span>";
          if (t.splits && t.splits.length) rowFlags += ' <span class="badge-info">Split (' + esc(t.splits.length) + ")</span>";
          if (t.evidence && t.evidence.source_citation) rowFlags += ' <span class="evidence-citation">' + esc(t.evidence.source_citation) + "</span>";
          if (t.client_question) rowFlags += '<div class="reason-sub">Q: ' + esc(t.client_question) + "</div>";
          html += "<tr><td>#" + esc(t.bank_txn_id) + "</td><td>" + esc(t.txn_date) + "</td><td><code>" + esc(t.bank_account_code) + "</code></td><td>" + esc(t.raw_description) + "</td>" +
            '<td class="num">' + esc(fmtCents(t.signed_cents)) + "</td><td>" + rowFlags + "</td><td><div class=\"btn-row\">" +
            (t.status !== "posted"
              ? '<button type="button" class="btn btn-sec btn-xs" data-action="split-txn" data-txn-id="' + esc(t.bank_txn_id) + '">Split</button>' +
                '<button type="button" class="btn btn-sec btn-xs" data-action="xfer-txn" data-txn-id="' + esc(t.bank_txn_id) + '">Xfer</button>' +
                '<button type="button" class="btn btn-sec btn-xs" data-action="ask-txn" data-txn-id="' + esc(t.bank_txn_id) + '">Ask</button>'
              : '<span class="hint">JE #' + esc(t.posted_entry_id) + "</span>") +
            "</div></td></tr>";
        });
        html += "</tbody></table></td></tr>";
      }
    });

    html += "</tbody></table>";
    return html;
  }

  function renderReviewQueue() {
    const data = STATE.queueData;
    if (!data) return;

    const c = data.counts_by_status || {};
    const ec = data.exception_counts || {};
    $("ready-count-badge").textContent = String(c.ready || 0);
    let countsHtml =
      '<span class="badge-warn">Needs Review: ' + esc(c.needs_review || 0) + "</span>" +
      '<span class="badge-info">Ready: ' + esc(c.ready || 0) + "</span>" +
      '<span class="badge-err">Ask Client: ' + esc(c.ask_client || 0) + "</span>" +
      '<span class="badge-ok">Posted: ' + esc(c.posted || 0) + "</span>" +
      '<span class="badge-muted">Excluded: ' + esc(c.excluded_dup || 0) + "</span>";
    if (ec.guardrail_block) countsHtml += ' <span class="badge-err">Guardrail: ' + esc(ec.guardrail_block) + "</span>";
    if (ec.category_drift) countsHtml += ' <span class="badge-warn">Drift: ' + esc(ec.category_drift) + "</span>";
    if (ec.low_confidence) countsHtml += ' <span class="badge-purple">Low Conf: ' + esc(ec.low_confidence) + "</span>";
    if (ec.uncategorized) countsHtml += ' <span class="badge-muted">Uncategorized: ' + esc(ec.uncategorized) + "</span>";
    if (data.routine_count) countsHtml += ' <span class="badge-ok">Routine: ' + esc(data.routine_count) + "</span>";
    $("queue-status-counts").innerHTML = countsHtml;

    const search = ($("queue-search").value || "").trim().toLowerCase();
    const groups = (data.groups || []).filter((g) => {
      if (!search) return true;
      if ((g.norm_payee || "").toLowerCase().includes(search)) return true;
      return (g.transactions || []).some((t) => (t.raw_description || "").toLowerCase().includes(search));
    });
    STATE.visibleGroups = groups;
    if (STATE.selectedGroupIdx >= groups.length) {
      STATE.selectedGroupIdx = Math.max(0, groups.length - 1);
    }

    const box = $("review-queue-container");
    if (!groups.length) {
      box.innerHTML = '<p class="hint">No transaction groups match the current filter.</p>';
      renderEvidencePane();
      return;
    }

    syncAccountPickerToSelected();

    const exceptionEntries = [];
    const routineEntries = [];
    groups.forEach((g, idx) => {
      if (g.exception_bucket === "routine_rule_match") {
        routineEntries.push({ group: g, idx });
      } else {
        exceptionEntries.push({ group: g, idx });
      }
    });

    let html = "";
    if (exceptionEntries.length) {
      html += '<div class="queue-section-head"><span>Exceptions Requiring Review (' + esc(exceptionEntries.length) + ")</span>" +
        '<span class="hint">Sorted: Guardrail → Category Drift → Low Confidence → Uncategorized</span></div>';
      html += renderGroupTableHtml(exceptionEntries);
    }

    if (routineEntries.length) {
      const showRoutine = !STATE.routineCollapsed || exceptionEntries.length === 0;
      const chev = showRoutine ? "▾" : "▸";
      html += '<div class="routine-section">' +
        '<div class="routine-header">' +
        '<button type="button" class="routine-toggle-btn" data-action="toggle-routine">' + chev + " Routine Rule Matches (" + esc(routineEntries.length) + ")</button>" +
        '<button type="button" class="btn btn-primary btn-xs" data-action="bulk-approve-routine">Bulk-Approve Routine Matches</button>' +
        "</div>";
      if (showRoutine) {
        html += renderGroupTableHtml(routineEntries);
      }
      html += "</div>";
    }

    box.innerHTML = html;
    renderEvidencePane();
  }

  function getSelectedGroup() {
    if (!STATE.visibleGroups.length) return null;
    return STATE.visibleGroups[STATE.selectedGroupIdx] || null;
  }

  function findTxnById(tid) {
    for (const g of STATE.visibleGroups) {
      for (const t of (g.transactions || [])) {
        if (Number(t.bank_txn_id) === Number(tid)) return t;
      }
    }
    return null;
  }

  function syncAccountPickerToSelected() {
    const g = getSelectedGroup();
    if (!g) return;
    const picker = $("active-account-picker");
    if (g.suggested_account_code) {
      picker.value = g.suggested_account_code;
    }
  }

  function currentReviewActor() {
    const el = $("review-actor-name");
    return (el && el.value.trim()) ? el.value.trim() : "cpa";
  }

  async function approveGroup(group) {
    if (!group || group.status === "posted") return;
    setInlineError("queue-action-error", "");
    const acct = $("active-account-picker").value || group.suggested_account_code;
    if (!acct) {
      setInlineError("queue-action-error", "Select a GL account in the account picker (press /) before approving.");
      $("active-account-picker").focus();
      return;
    }
    try {
      await api("/api/smb/review/approve", {
        slug: STATE.activeSlug,
        bank_txn_ids: group.bank_txn_ids,
        target_account_code: acct,
        actor: currentReviewActor(),
      });
      showBanner("Approved " + group.txn_count + " transaction(s) for " + group.norm_payee + " → " + acct, "ok");
      await loadReviewTab();
    } catch (err) {
      setInlineError("queue-action-error", err.message);
    }
  }

  function openRuleModal(group) {
    if (!group || group.status === "posted") return;
    STATE.pendingRuleGroup = group;
    $("rule-pattern").value = group.norm_payee || "";
    $("rule-account").value = $("active-account-picker").value || group.suggested_account_code || "";
    $("rule-scope").value = "client";
    $("rule-auto-approve").checked = false;
    setInlineError("rule-error", "");
    openModal("modal-rule");
  }

  async function markGroupDraw(group) {
    if (!group || group.status === "posted") return;
    setInlineError("queue-action-error", "");
    try {
      await api("/api/smb/review/owner-draw", {
        slug: STATE.activeSlug,
        bank_txn_ids: group.bank_txn_ids,
        actor: currentReviewActor(),
      });
      showBanner("Marked " + group.txn_count + " transaction(s) as Owner Draw / Personal (3200/3100).", "ok");
      await loadReviewTab();
    } catch (err) {
      setInlineError("queue-action-error", err.message);
    }
  }

  async function markTransferForTxns(txns) {
    setInlineError("queue-action-error", "");
    try {
      for (const t of txns) {
        if (t.status === "posted") continue;
        await api("/api/smb/review/transfer", {
          slug: STATE.activeSlug,
          bank_txn_id: t.bank_txn_id,
          paired_bank_txn_id: t.paired_bank_txn_id || null,
          actor: currentReviewActor(),
        });
      }
      showBanner("Marked transfer ready (" + txns.length + " line(s)).", "ok");
      await loadReviewTab();
    } catch (err) {
      setInlineError("queue-action-error", err.message);
    }
  }

  function openSplitModal(txn) {
    if (!txn || txn.status === "posted") return;
    STATE.pendingSplitTxn = txn;
    $("split-txn-summary").textContent =
      "Txn #" + txn.bank_txn_id + " · " + txn.txn_date + " · " + txn.raw_description + " · Target Signed Amount: " + fmtCents(txn.signed_cents);
    setInlineError("split-error", "");

    const container = $("split-rows");
    container.innerHTML = "";
    const existing = (txn.splits && txn.splits.length >= 2) ? txn.splits : [
      { account_code: txn.signed_cents > 0 ? "4010" : "6220", signed_cents: txn.signed_cents, memo: "" },
      { account_code: txn.signed_cents > 0 ? "6272" : "6180", signed_cents: 0, memo: "" },
    ];
    existing.forEach((s) => addSplitRow(s.account_code, (Number(s.signed_cents || 0) / 100).toFixed(2), s.memo || ""));
    updateSplitBalanceIndicator();
    openModal("modal-split");
  }

  function addSplitRow(acctCode = "", dollars = "", memo = "") {
    const row = document.createElement("div");
    row.className = "split-line-row";
    row.innerHTML =
      '<select class="split-acct">' + accountOptionsHtml(acctCode) + "</select>" +
      '<input type="text" class="split-amt" placeholder="Signed $" value="' + esc(dollars) + '" />' +
      '<input type="text" class="split-memo" placeholder="Memo" value="' + esc(memo) + '" />' +
      '<button type="button" class="btn btn-sec btn-xs" data-action="remove-split-row">×</button>';
    $("split-rows").appendChild(row);
  }

  function updateSplitBalanceIndicator() {
    const txn = STATE.pendingSplitTxn;
    if (!txn) return;
    const rows = Array.from(document.querySelectorAll("#split-rows .split-line-row"));
    let sum = 0;
    let valid = true;
    rows.forEach((r) => {
      try {
        const c = parseDollarsToCents(r.querySelector(".split-amt").value);
        if (c != null) sum += c;
      } catch (_e) {
        valid = false;
      }
    });
    const ind = $("split-balance-indicator");
    const diff = txn.signed_cents - sum;
    if (!valid) {
      ind.className = "badge-err";
      ind.textContent = "Invalid dollar input";
    } else if (diff === 0) {
      ind.className = "badge-ok";
      ind.textContent = "Balanced (" + fmtCents(sum) + ")";
    } else {
      ind.className = "badge-warn";
      ind.textContent = "Remaining to allocate: " + fmtCents(diff);
    }
  }

  function openAskModal(txnIds, label) {
    STATE.pendingAskTxnIds = txnIds;
    $("ask-modal-summary").textContent = "Flagging " + txnIds.length + " transaction(s) for " + label;
    $("ask-question-text").value = "";
    setInlineError("ask-error", "");
    openModal("modal-ask-client");
  }

  // ==================== TAB 3: RECONCILE ====================

  async function loadReconcileTab() {
    if (!STATE.activeSlug) return;
    try {
      const data = await api("/api/smb/reconciliations?slug=" + encodeURIComponent(STATE.activeSlug));
      const rows = data.reconciliations || [];
      if (!rows.length) {
        $("recon-history-table").innerHTML = '<p class="hint">No statements reconciled yet.</p>';
      } else {
        let html = "<table><thead><tr><th>Acct</th><th>Period</th><th class=\"num\">Closing</th><th class=\"num\">Variance</th><th>Status</th><th>Preparer / Reviewer</th><th>Head Hash</th></tr></thead><tbody>";
        rows.forEach((r) => {
          const signoffTxt = (r.prepared_by ? "Prep: " + r.prepared_by : "—") + (r.reviewed_by ? " · Rev: " + r.reviewed_by : "");
          html += "<tr><td><code>" + esc(r.account_code) + "</code></td><td>" + esc(r.period_start + " → " + r.period_end) + "</td>" +
            '<td class="num">' + esc(fmtCents(r.closing_cents)) + "</td>" +
            '<td class="num">' + esc(fmtCents(r.variance_cents)) + "</td>" +
            "<td>" + (r.status === "reconciled" ? '<span class="badge-ok">Reconciled</span>' : '<span class="badge-warn">Draft</span>') + "</td>" +
            "<td>" + esc(signoffTxt) + "</td>" +
            "<td><code>" + esc(String(r.head_hash || "").slice(0, 12)) + "</code></td></tr>";
        });
        html += "</tbody></table>";
        $("recon-history-table").innerHTML = html;
      }
    } catch (err) {
      showBanner("Failed to load reconciliations: " + err.message, "err");
    }
  }

  async function runReconcileAction(finalize) {
    if (!STATE.activeSlug) return;
    try {
      const baId = parseInt($("recon-account").value, 10);
      if (!baId) throw new Error("Select a bank/card account.");
      const openCents = parseDollarsToCents($("recon-opening").value);
      const closeCents = parseDollarsToCents($("recon-closing").value);
      if (openCents == null || closeCents == null) throw new Error("Enter opening and closing statement balances.");
      const batchVal = $("recon-batch").value;
      const reconActor = ($("recon-actor-name") ? $("recon-actor-name").value.trim() : "") || "cpa";
      const payload = {
        slug: STATE.activeSlug,
        bank_account_id: baId,
        period_start: $("recon-start").value,
        period_end: $("recon-end").value,
        opening_cents: openCents,
        closing_cents: closeCents,
        batch_id: batchVal ? parseInt(batchVal, 10) : null,
        reconciled_by: reconActor,
        prepared_by: reconActor,
        note: $("recon-note").value.trim(),
      };
      const endpoint = finalize ? "/api/smb/reconcile/finalize" : "/api/smb/reconcile/compute";
      const res = await api(endpoint, payload);
      STATE.lastReconCheck = res;
      $("btn-recon-finalize").disabled = !res.can_reconcile;

      let html = '<div class="banner ' + (res.can_reconcile ? "banner-ok" : "banner-warn") + '">' +
        (finalize ? "RECONCILIATION FINALIZED &amp; SIGNED OFF" : (res.can_reconcile ? "READY TO FINALIZE ($0.00 Variance · Chain Verified)" : "BLOCKED — RESOLVE VARIANCE / UNPOSTED ROWS")) +
        "</div>" +
        "<table><tbody>" +
        "<tr><td>GL Opening</td><td class=\"num\">" + esc(fmtCents(res.gl_opening_cents)) + "</td></tr>" +
        "<tr><td>Statement Opening</td><td class=\"num\">" + esc(fmtCents(res.opening_cents)) + "</td></tr>" +
        "<tr><td>GL Closing</td><td class=\"num\">" + esc(fmtCents(res.gl_closing_cents)) + "</td></tr>" +
        "<tr><td>Statement Closing</td><td class=\"num\">" + esc(fmtCents(res.closing_cents)) + "</td></tr>" +
        "<tr><td><strong>Closing Variance</strong></td><td class=\"num\"><strong>" + esc(fmtCents(res.variance_cents)) + "</strong></td></tr>" +
        "<tr><td>Unposted Txns in Period</td><td class=\"num\">" + esc(res.unposted_txn_count) + "</td></tr>" +
        "</tbody></table>";
      if (res.blocking_reasons && res.blocking_reasons.length) {
        html += '<ul class="mt-10">' + res.blocking_reasons.map((r) => "<li>" + esc(r) + "</li>").join("") + "</ul>";
      }
      $("recon-result-box").innerHTML = html;
      if (finalize) {
        showBanner("Statement reconciled and locked with head hash " + String(res.head_hash || "").slice(0, 12), "ok");
        await loadReconcileTab();
      }
    } catch (err) {
      $("recon-result-box").innerHTML = '<div class="banner banner-err">' + esc(err.message) + "</div>";
    }
  }

  // ==================== TAB 4: WORKPAPERS & REPORTS ====================

  async function runActiveReport() {
    if (!STATE.activeSlug) return;
    const slug = encodeURIComponent(STATE.activeSlug);
    const ty = $("report-year").value || "2026";
    const sdate = $("report-start").value || (ty + "-01-01");
    const edate = $("report-end").value || (ty + "-12-31");
    const box = $("report-output-container");
    box.innerHTML = '<p class="hint">Computing exact integer-cent workpaper...</p>';

    try {
      if (STATE.activeReport === "schedule-c") {
        const d = await api("/api/smb/reports/lead-sheet?slug=" + slug + "&tax_year=" + encodeURIComponent(ty));
        if (!d.template || d.template === "schedule-c-cash") {
          renderScheduleC(d);
        } else {
          renderEntityLeadSheet(d);
        }
      } else if (STATE.activeReport === "pnl") {
        const d = await api("/api/smb/reports/pnl?slug=" + slug + "&start_date=" + encodeURIComponent(sdate) + "&end_date=" + encodeURIComponent(edate));
        renderPnL(d);
      } else if (STATE.activeReport === "balance-sheet") {
        const d = await api("/api/smb/reports/balance-sheet?slug=" + slug + "&as_of=" + encodeURIComponent(edate));
        renderBalanceSheet(d);
      } else if (STATE.activeReport === "cash-flow") {
        const d = await api("/api/smb/reports/cash-flow?slug=" + slug + "&start_date=" + encodeURIComponent(sdate) + "&end_date=" + encodeURIComponent(edate));
        renderCashFlowDirect(d);
      } else if (STATE.activeReport === "prior-audit") {
        renderPriorBookAuditPanel(slug, ty, sdate, edate);
      } else {
        const d = await api("/api/smb/reports/trial-balance?slug=" + slug + "&as_of=" + encodeURIComponent(edate));
        renderTrialBalance(d);
      }
    } catch (err) {
      box.innerHTML = '<div class="banner banner-err">' + esc(err.message) + "</div>";
    }
  }

  function renderEntityLeadSheet(d) {
    const bridge = d.book_to_tax_bridge || {};
    const rowsHtml = (d.lines || []).length
      ? d.lines.map((ln) =>
          "<tr><td><strong>Line " + esc(ln.form_line) + "</strong></td>" +
          "<td>" + esc(ln.part) + "</td>" +
          "<td>" + esc(ln.label) + "</td>" +
          '<td class="num">' + esc(ln.book_formatted) + "</td>" +
          '<td class="num">' + esc(ln.disallowed_formatted) + "</td>" +
          '<td class="num"><strong>' + esc(ln.tax_formatted) + "</strong></td>" +
          '<td class="num">' + esc(ln.entry_count) + "</td></tr>"
        ).join("")
      : '<tr><td colspan="7" class="hint">No posted activity for this tax year.</td></tr>';

    let propHtml = "";
    if (d.template === "schedule-e-rental" && (d.properties || []).length) {
      propHtml = '<h3 class="mt-14">Per-Property Schedule E Breakdown</h3>' +
        '<table class="data-table"><thead><tr><th>Property</th><th class="num">Rents (L3)</th><th class="num">Depreciation (L18)</th><th class="num">Total Expenses (L20)</th><th class="num">Net Rental (L21)</th></tr></thead><tbody>' +
        d.properties.map((p) =>
          "<tr><td><strong>" + esc(p.fund_code) + "</strong> — " + esc(p.property_name) + "</td>" +
          '<td class="num">' + esc(p.line_3_rents_received_formatted) + "</td>" +
          '<td class="num">' + esc(p.line_18_depreciation_formatted) + "</td>" +
          '<td class="num">' + esc(p.line_20_total_expenses_formatted) + "</td>" +
          '<td class="num"><strong>' + esc(p.line_21_net_rental_income_formatted) + "</strong></td></tr>"
        ).join("") + "</tbody></table>";
    }

    const eqMemo = d.shareholder_equity_memo || d.partner_capital_memo || d.owner_equity_memo || null;
    const eqHtml = eqMemo
      ? '<div class="banner banner-info mt-14"><strong>Equity / Capital Memo:</strong> ' + esc(eqMemo.note || "") + "</div>"
      : "";
    const advHtml = (d.advisories || []).length
      ? (d.advisories || []).map((a) => '<div class="banner banner-warn mt-10">' + esc(a) + "</div>").join("")
      : "";
    const corpTaxSub = d.template === "c-corp-1120" && d.estimated_corp_tax_21pct_formatted
      ? " · Est. 21% Tax (IRC § 11(b)): <strong>" + esc(d.estimated_corp_tax_21pct_formatted) + "</strong>"
      : "";
    const otherM1Label = d.template === "c-corp-1120" && bridge.federal_income_tax_m1_cents
      ? "Add-Back: Federal Income Tax M-1 Line 2 (" + esc(bridge.federal_income_tax_m1_formatted) + ") & Other M-1"
      : "Add-Back: Other Nondeductible / M-1 Adjustments";

    const badge = bridge.reconciles
      ? '<span class="badge badge-ok">M-1 BRIDGE RECONCILED</span>'
      : '<span class="badge badge-err">M-1 BRIDGE VARIANCE</span>';

    $("report-output-container").innerHTML =
      '<div class="card-head"><div><h2>' + esc(d.form || "Entity Tax Lead Sheet") + " (" + esc(d.tax_year) + ")</h2>" +
      '<p class="hint">' + esc(d.display_name) + " · Template: " + esc(d.template) + " · Net Tax Income: <strong>" + esc(d.tax_net_income_formatted) + "</strong>" + corpTaxSub + "</p></div><div>" + badge + "</div></div>" +
      '<table class="data-table"><thead><tr><th>Line</th><th>Part</th><th>Description</th><th class="num">Book</th><th class="num">Disallowed</th><th class="num">Tax Return</th><th class="num">Entries</th></tr></thead><tbody>' +
      rowsHtml +
      '<tr class="row-total"><td colspan="5">Reconciled Tax Net Income / (Loss)</td><td class="num">' + esc(d.tax_net_income_formatted) + "</td><td></td></tr></tbody></table>" +
      propHtml +
      '<h3 class="mt-14">Book-to-Tax M-1 Bridge</h3>' +
      '<table class="data-table"><tbody>' +
      '<tr><td>Book Net Income</td><td class="num">' + esc(bridge.book_net_income_formatted) + "</td></tr>" +
      '<tr><td>Add-Back: 50% Meals Disallowed (IRC § 274(n))</td><td class="num">' + esc(bridge.meals_50pct_disallowed_formatted) + "</td></tr>" +
      '<tr><td>Add-Back: Nondeductible Penalties (IRC § 162(f))</td><td class="num">' + esc(bridge.nondeductible_penalties_formatted) + "</td></tr>" +
      "<tr><td>" + otherM1Label + '</td><td class="num">' + esc(bridge.other_disallowed_formatted || "$0.00") + "</td></tr>" +
      '<tr><td>Total M-1 Adjustments</td><td class="num">' + esc(bridge.total_addbacks_formatted || "$0.00") + "</td></tr>" +
      '<tr class="row-total"><td>Reconciled Tax Net Income</td><td class="num">' + esc(d.tax_net_income_formatted) + "</td></tr>" +
      "</tbody></table>" + advHtml + eqHtml;
  }

  function renderPriorBookAuditPanel(slug, ty, sdate, edate) {
    const saved = STATE.priorAuditForm || { tbCsv: "", glCsv: "", priorTaxIncome: "", materiality: "500.00" };
    const box = $("report-output-container");
    box.innerHTML =
      '<div class="card-head"><div><h2>Audit Prior Bookkeeper — Trial Balance &amp; GL Forensic Tie-Out</h2>' +
      '<p class="hint">Compare a prior bookkeeper\'s QuickBooks / Xero / Excel Trial Balance CSV (or General Ledger CSV) against this workspace\'s $0.00-reconciled rebuild in exact integer cents.</p></div></div>' +
      '<div class="form-grid mt-10">' +
      '<div class="span-2">' +
      '<label for="pa-tb-file">1. Prior Trial Balance or Account Summary CSV (Account, Debit, Credit — or Account, Amount)</label>' +
      '<input id="pa-tb-file" type="file" accept=".csv,text/csv" />' +
      '<textarea id="pa-tb-csv" rows="5" class="mt-10" placeholder="Account,Debit,Credit&#10;1010 Operating Checking,14250.00,0.00&#10;4010 Gross Receipts,0.00,120000.00&#10;6197 Business Meals,4000.00,0.00">' + esc(saved.tbCsv) + "</textarea>" +
      "</div>" +
      '<div class="span-2">' +
      '<label for="pa-gl-file">2. Optional Prior General Ledger CSV (runs AU-C 240 unbalanced JE, duplicate &amp; Benford testing)</label>' +
      '<input id="pa-gl-file" type="file" accept=".csv,text/csv" />' +
      '<textarea id="pa-gl-csv" rows="3" class="mt-10" placeholder="Optional: Date,Entry ID,Account,Description,Debit,Credit">' + esc(saved.glCsv) + "</textarea>" +
      "</div>" +
      "<div>" +
      '<label for="pa-prior-tax">Prior Filed Return Net Business Income ($, optional)</label>' +
      '<input id="pa-prior-tax" type="text" placeholder="Leave blank to derive from prior books" value="' + esc(saved.priorTaxIncome) + '" />' +
      "</div>" +
      "<div>" +
      '<label for="pa-materiality">Amendment Materiality Floor ($)</label>' +
      '<input id="pa-materiality" type="text" value="' + esc(saved.materiality || "500.00") + '" />' +
      "</div>" +
      '<div class="span-2 btn-row">' +
      '<button type="button" class="btn btn-primary" id="btn-pa-execute">Run Deterministic Prior-Books Audit</button>' +
      '<button type="button" class="btn btn-sec hidden" id="btn-pa-download-md">Download Audit Workpaper (.md)</button>' +
      "</div>" +
      "</div>" +
      '<div id="pa-audit-results" class="mt-14"></div>';

    const bindCsvFile = (inputId, areaId) => {
      const inp = $(inputId);
      const area = $(areaId);
      if (!inp || !area) return;
      inp.addEventListener("change", () => {
        const f = inp.files && inp.files[0];
        if (!f) return;
        const reader = new FileReader();
        reader.onload = () => {
          area.value = String(reader.result || "");
        };
        reader.readAsText(f);
      });
    };
    bindCsvFile("pa-tb-file", "pa-tb-csv");
    bindCsvFile("pa-gl-file", "pa-gl-csv");

    const btnRun = $("btn-pa-execute");
    const btnDl = $("btn-pa-download-md");
    const resDiv = $("pa-audit-results");

    if (btnDl) {
      btnDl.addEventListener("click", async () => {
        const md = STATE.lastPriorAuditMd || "";
        if (!md) return;
        try {
          await saveBlobFile(
            new Blob([md], { type: "text/markdown;charset=utf-8" }),
            slug + "_prior_bookkeeper_audit_ty" + ty + ".md"
          );
        } catch (err) {
          showBanner("Save failed: " + err.message, "err");
        }
      });
    }

    if (btnRun && resDiv) {
      btnRun.addEventListener("click", async () => {
        const tbCsv = ($("pa-tb-csv") ? $("pa-tb-csv").value : "").trim();
        const glCsv = ($("pa-gl-csv") ? $("pa-gl-csv").value : "").trim();
        const priorTax = ($("pa-prior-tax") ? $("pa-prior-tax").value : "").trim();
        const matStr = ($("pa-materiality") ? $("pa-materiality").value : "500.00").trim() || "500.00";
        STATE.priorAuditForm = { tbCsv, glCsv, priorTaxIncome: priorTax, materiality: matStr };

        if (!tbCsv && !glCsv) {
          resDiv.innerHTML = '<div class="banner banner-err">Paste or choose a Prior Trial Balance CSV or General Ledger CSV first.</div>';
          return;
        }
        btnRun.disabled = true;
        resDiv.innerHTML = '<p class="hint">Auditing prior bookkeeper balances in exact integer cents...</p>';
        try {
          const payload = {
            slug: decodeURIComponent(slug),
            tax_year: Number(ty) || 2026,
            start_date: sdate,
            end_date: edate,
            materiality_threshold: matStr,
          };
          if (tbCsv) payload.prior_tb_csv = tbCsv;
          if (glCsv) payload.prior_gl_csv = glCsv;
          if (priorTax) payload.prior_reported_tax_income = priorTax;

          const r = await api("/api/smb/audit-prior-books", payload);
          STATE.lastPriorAuditMd = r.markdown || "";
          if (btnDl && STATE.lastPriorAuditMd) {
            btnDl.classList.remove("hidden");
          }
          renderPriorAuditResult(resDiv, r);
        } catch (err) {
          resDiv.innerHTML = '<div class="banner banner-err">' + esc(err.message) + "</div>";
        } finally {
          btnRun.disabled = false;
        }
      });
    }
  }

  function renderPriorAuditResult(container, r) {
    const s = r.summary || {};
    const a = r.amendment_assessment || {};
    const verdict = a.verdict || "UNKNOWN";
    const badgeCls =
      verdict === "CLEAN_TIE_OUT"
        ? "badge-ok"
        : verdict === "AMENDMENT_REVIEW_RECOMMENDED"
          ? "badge-err"
          : "badge-warn";
    const corpRow = a.estimated_c_corp_21pct_tax_delta_formatted
      ? "<tr><td>Estimated 21% C-Corp Tax Impact (IRC § 11(b))</td><td>—</td><td>—</td><td class=\"num\"><strong>" +
        esc(a.estimated_c_corp_21pct_tax_delta_formatted) +
        "</strong></td></tr>"
      : "";
    const findingsHtml = (r.findings || []).length
      ? "<ul class=\"mt-10\">" +
        r.findings
          .map(
            (f) =>
              "<li><strong>[" + esc((f.severity || "").toUpperCase()) + " · " + esc(f.code) + "]</strong> " + esc(f.summary) + "</li>"
          )
          .join("") +
        "</ul>"
      : '<div class="banner banner-ok mt-10">Zero discrepancies or forensic anomalies detected ($0.00 exact tie-out).</div>';

    const discRows = (r.discrepant_accounts || []).length
      ? r.discrepant_accounts
          .map(
            (x) =>
              "<tr><td><code>" +
              esc(x.account_code) +
              "</code></td><td>" +
              esc(x.account_name) +
              "</td><td>" +
              esc(x.acct_type) +
              '</td><td class="num">' +
              esc(x.prior_formatted) +
              '</td><td class="num">' +
              esc(x.rebuilt_formatted) +
              '</td><td class="num"><strong>' +
              esc(x.variance_formatted) +
              "</strong></td></tr>"
          )
          .join("")
      : '<tr><td colspan="6" class="hint">All matched accounts tied out to $0.00.</td></tr>';

    container.innerHTML =
      '<div class="card-head"><div><h3>Audit Verdict: ' +
      esc(verdict) +
      " (" +
      esc(a.amended_form || "") +
      ')</h3><p class="hint">' +
      esc(a.reason || "") +
      "</p></div><div><span class=\"badge " +
      badgeCls +
      '">' +
      esc(verdict) +
      "</span></div></div>" +
      '<table class="data-table mt-10"><thead><tr><th>Metric</th><th class="num">Prior Bookkeeper</th><th class="num">LocalCPA Rebuild</th><th class="num">Variance (Prior - Rebuilt)</th></tr></thead><tbody>' +
      "<tr><td>Gross Revenue / Receipts</td><td class=\"num\">" + esc(s.prior_revenue_formatted) + '</td><td class="num">' + esc(s.rebuilt_revenue_formatted) + '</td><td class="num"><strong>' + esc(s.revenue_variance_formatted) + "</strong></td></tr>" +
      "<tr><td>Total COGS &amp; Operating Expenses (Book)</td><td class=\"num\">" + esc(s.prior_expenses_book_formatted) + '</td><td class="num">' + esc(s.rebuilt_expenses_book_formatted) + '</td><td class="num"><strong>' + esc(s.expenses_book_variance_formatted) + "</strong></td></tr>" +
      '<tr class="row-total"><td>Book Net Income</td><td class="num">' + esc(s.prior_book_net_income_formatted) + '</td><td class="num">' + esc(s.rebuilt_book_net_income_formatted) + '</td><td class="num">' + esc(s.book_net_income_variance_formatted) + "</td></tr>" +
      '<tr class="row-total"><td>Tax-Return Net Income (' + esc(r.tax_form) + ')</td><td class="num">' + esc(s.prior_tax_income_formatted) + '</td><td class="num">' + esc(s.rebuilt_tax_net_income_formatted) + '</td><td class="num">' + esc(s.tax_income_variance_formatted) + "</td></tr>" +
      "<tr><td>Cash &amp; Credit-Card Recon Discrepancy (Abs)</td><td class=\"num\">—</td><td class=\"num\">$0.00</td><td class=\"num\"><strong>" + esc(s.cash_and_card_abs_variance_formatted) + "</strong></td></tr>" +
      "<tr><td>Prior Trial Balance Imbalance (Dr - Cr)</td><td class=\"num\">" + esc(s.prior_tb_imbalance_formatted) + '</td><td class="num">$0.00</td><td class="num"><strong>' + esc(s.prior_tb_imbalance_formatted) + "</strong></td></tr>" +
      corpRow +
      "</tbody></table>" +
      '<h3 class="mt-14">Diagnostic Findings</h3>' +
      findingsHtml +
      '<h3 class="mt-14">Account-Level Discrepancies</h3>' +
      '<table class="data-table"><thead><tr><th>Code</th><th>Account</th><th>Type</th><th class="num">Prior Books</th><th class="num">LocalCPA Rebuild</th><th class="num">Variance</th></tr></thead><tbody>' +
      discRows +
      "</tbody></table>";
  }

  function renderCashFlowDirect(d) {
    function secTable(title, items, netFmt) {
      const rows = (items || []).length
        ? items.map((r) =>
            "<tr><td>" + esc(r.account_code) + "</td><td>" + esc(r.account_name) + "</td>" +
            '<td class="num">' + esc(r.inflows_formatted) + "</td>" +
            '<td class="num">' + esc(r.outflows_formatted) + "</td>" +
            '<td class="num"><strong>' + esc(r.net_formatted) + "</strong></td></tr>"
          ).join("")
        : '<tr><td colspan="5" class="hint">No cash activity in period.</td></tr>';
      return '<h3 class="mt-14">' + esc(title) + "</h3>" +
        '<table class="data-table"><thead><tr><th>Code</th><th>Account</th><th class="num">Inflows</th><th class="num">Outflows</th><th class="num">Net Cash</th></tr></thead><tbody>' +
        rows +
        '<tr class="row-total"><td colspan="4">Net Cash from ' + esc(title) + '</td><td class="num">' + esc(netFmt) + "</td></tr></tbody></table>";
    }
    const badge = d.reconciles
      ? '<span class="badge badge-ok">TIED ($0.00 variance)</span>'
      : '<span class="badge badge-err">VARIANCE ' + esc(d.variance_formatted) + "</span>";
    $("report-output-container").innerHTML =
      '<div class="card-head"><div><h2>Statement of Cash Flows — Direct Method (' + esc(d.start_date) + " to " + esc(d.end_date) + ")</h2>" +
      '<p class="hint">' + esc(d.standard) + " · Fund: " + esc(d.fund_code) + "</p></div><div>" + badge + "</div></div>" +
      secTable("Operating Activities", d.operating_activities, d.net_cash_operating_formatted) +
      secTable("Investing Activities", d.investing_activities, d.net_cash_investing_formatted) +
      secTable("Financing Activities", d.financing_activities, d.net_cash_financing_formatted) +
      '<h3 class="mt-14">Cash Reconciliation (ASC 230)</h3>' +
      '<table class="data-table"><tbody>' +
      "<tr><td>Opening Cash (&lt; " + esc(d.start_date) + ')</td><td class="num">' + esc(d.opening_cash_formatted) + "</td></tr>" +
      '<tr><td>Net Change in Cash (Operating + Investing + Financing)</td><td class="num">' + esc(d.net_change_in_cash_formatted) + "</td></tr>" +
      '<tr class="row-total"><td>Ending Cash (&le; ' + esc(d.end_date) + ')</td><td class="num">' + esc(d.ending_cash_formatted) + "</td></tr>" +
      "</tbody></table>";
  }

  function renderScheduleC(d) {
    const bridge = d.book_to_tax_bridge || {};
    const eq = d.owner_equity_memo || {};

    function lineRows(lines) {
      return (lines || []).map((ln) =>
        '<tr class="clickable-row" data-drill-tax-line="' + esc(ln.tax_line) + '">' +
        "<td><code>" + esc(ln.form_line) + "</code></td>" +
        "<td>" + esc(ln.label) + "</td>" +
        '<td class="num">' + esc(ln.book_formatted) + "</td>" +
        '<td class="num">' + esc(ln.disallowed_formatted) + "</td>" +
        '<td class="num"><strong>' + esc(ln.tax_formatted) + "</strong></td></tr>"
      ).join("");
    }

    let html =
      '<div class="card-head"><div><h2>' + esc(d.form) + " — " + esc(d.display_name) + " (TY" + esc(d.tax_year) + ")</h2>" +
      '<p class="hint">Click any Schedule C line or Part V account to drill down into linked General Ledger entries and source bank statement rows.</p></div>' +
      '<span class="' + (bridge.reconciles ? "badge-ok" : "badge-err") + '">M-1 Bridge: ' + (bridge.reconciles ? "Reconciled" : "Discrepancy") + "</span></div>" +
      "<h3>Part I — Income</h3>" +
      "<table><thead><tr><th>Line</th><th>Description</th><th class=\"num\">Book</th><th class=\"num\">Adj</th><th class=\"num\">Tax Return</th></tr></thead><tbody>" +
      lineRows(d.part_i_income) +
      "<tr><th>Line 7</th><th>Gross Income</th><th class=\"num\"></th><th class=\"num\"></th><th class=\"num\">" + esc(d.line_7_gross_income_formatted) + "</th></tr>" +
      "</tbody></table>" +
      "<h3>Part III — Cost of Goods Sold</h3>" +
      "<table><thead><tr><th>Line</th><th>Description</th><th class=\"num\">Book</th><th class=\"num\">Adj</th><th class=\"num\">Tax Return</th></tr></thead><tbody>" +
      lineRows(d.part_iii_cogs) +
      "<tr><th>Line 4/42</th><th>Total COGS</th><th class=\"num\"></th><th class=\"num\"></th><th class=\"num\">" + esc(d.line_4_cogs_formatted) + "</th></tr>" +
      "</tbody></table>" +
      "<h3>Part II — Expenses (Lines 8–26)</h3>" +
      "<table><thead><tr><th>Line</th><th>Description</th><th class=\"num\">Book</th><th class=\"num\">Disallowed</th><th class=\"num\">Tax Deductible</th></tr></thead><tbody>" +
      lineRows(d.part_ii_expenses) +
      "</tbody></table>" +
      "<h3>Part V — Other Expenses (Line 27a Itemized)</h3>" +
      "<table><thead><tr><th>GL Code</th><th>Account</th><th class=\"num\">Book</th><th class=\"num\">Disallowed</th><th class=\"num\">Tax Deductible</th></tr></thead><tbody>" +
      ((d.part_v_other_expenses || []).map((a) =>
        '<tr class="clickable-row" data-drill-acct="' + esc(a.account_code) + '"><td><code>' + esc(a.account_code) + "</code></td><td>" + esc(a.account_name) + "</td>" +
        '<td class="num">' + esc(a.book_formatted) + '</td><td class="num">' + esc(a.disallowed_formatted) + '</td><td class="num"><strong>' + esc(a.tax_formatted) + "</strong></td></tr>"
      ).join("") || '<tr><td colspan="5" class="hint">No Part V activity.</td></tr>') +
      "<tr><th colspan=\"4\">Line 28 — Total Expenses</th><th class=\"num\">" + esc(d.line_28_total_expenses_formatted) + "</th></tr>" +
      "<tr><th colspan=\"4\">Line 31 — Net Profit (Tentative)</th><th class=\"num\">" + esc(d.line_31_tentative_profit_formatted) + "</th></tr>" +
      "</tbody></table>" +
      '<div class="grid-2 mt-16">' +
      '<div class="card"><h3>M-1 Book-to-Tax Bridge</h3><table><tbody>' +
      "<tr><td>Book Net Income</td><td class=\"num\">" + esc(bridge.book_net_income_formatted) + "</td></tr>" +
      "<tr><td>+ 50% Meals Disallowed (IRC § 274(n))</td><td class=\"num\">" + esc(bridge.meals_50pct_disallowed_formatted) + "</td></tr>" +
      "<tr><td>+ Nondeductible Penalties (IRC § 162(f))</td><td class=\"num\">" + esc(bridge.nondeductible_penalties_formatted) + "</td></tr>" +
      "<tr><td>+ Other Disallowed / Adjustments</td><td class=\"num\">" + esc(bridge.other_disallowed_formatted) + "</td></tr>" +
      "<tr><th>Schedule C Line 31 Net Profit</th><th class=\"num\">" + esc(bridge.line_31_tentative_profit_formatted) + "</th></tr>" +
      "</tbody></table></div>" +
      '<div class="card"><h3>Owner Equity Memo (Excluded from Schedule C)</h3><p class="hint">' + esc(eq.note) + "</p><table><tbody>" +
      "<tr><td>Owner Contributions (3100)</td><td class=\"num\">" + esc(eq.owner_contributions_formatted) + "</td></tr>" +
      "<tr><td>Owner Draws &amp; Personal (3200)</td><td class=\"num\">" + esc(eq.owner_draws_formatted) + "</td></tr>" +
      "<tr><td>Owner Est. Taxes Paid (3300)</td><td class=\"num\">" + esc(eq.owner_est_taxes_paid_formatted) + "</td></tr>" +
      "</tbody></table></div></div>";

    $("report-output-container").innerHTML = html;
  }

  function renderPnL(d) {
    function secRows(arr) {
      return (arr || []).map((a) =>
        '<tr class="clickable-row" data-drill-acct="' + esc(a.account_code) + '"><td><code>' + esc(a.account_code) + "</code></td><td>" + esc(a.account_name) + "</td>" +
        '<td class="num">' + esc(a.book_formatted) + '</td><td class="num">' + esc(a.disallowed_formatted) + '</td><td class="num">' + esc(a.tax_deductible_formatted) + "</td></tr>"
      ).join("");
    }
    $("report-output-container").innerHTML =
      "<h2>Profit &amp; Loss (Book vs. Tax) · " + esc(d.start_date) + " to " + esc(d.end_date) + "</h2>" +
      "<table><thead><tr><th>Code</th><th>Account</th><th class=\"num\">Book</th><th class=\"num\">Disallowed</th><th class=\"num\">Tax Deductible</th></tr></thead><tbody>" +
      '<tr><th colspan="5">Income</th></tr>' + secRows(d.income) +
      "<tr><th colspan=\"2\">Total Income</th><th class=\"num\">" + esc(d.total_income_formatted) + "</th><th></th><th class=\"num\">" + esc(d.tax_total_income_formatted) + "</th></tr>" +
      '<tr><th colspan="5">COGS</th></tr>' + secRows(d.cogs) +
      '<tr><th colspan="5">Operating Expenses</th></tr>' + secRows(d.operating_expenses) +
      '<tr><th colspan="5">Nondeductible Expenses</th></tr>' + secRows(d.nondeductible_expenses) +
      "<tr><th colspan=\"2\">Net Income / Tax Profit</th><th class=\"num\">" + esc(d.book_net_income_formatted) + "</th><th class=\"num\">" + esc(d.non_deductible_addback_formatted) + "</th><th class=\"num\">" + esc(d.tax_net_profit_formatted) + "</th></tr>" +
      "</tbody></table>";
  }

  function renderBalanceSheet(d) {
    function bsRows(arr) {
      return (arr || []).map((a) =>
        '<tr class="clickable-row" data-drill-acct="' + esc(a.account_code) + '"><td><code>' + esc(a.account_code) + "</code></td><td>" + esc(a.account_name) + '</td><td class="num">' + esc(a.balance_formatted) + "</td></tr>"
      ).join("");
    }
    $("report-output-container").innerHTML =
      '<div class="card-head"><h2>Balance Sheet (Virtual Close) · As of ' + esc(d.as_of) + '</h2><span class="' + (d.balanced ? "badge-ok" : "badge-err") + '">' + (d.balanced ? "BALANCED (A == L + E)" : "OUT OF BALANCE") + "</span></div>" +
      "<table><thead><tr><th>Code</th><th>Account</th><th class=\"num\">Balance</th></tr></thead><tbody>" +
      '<tr><th colspan="3">Assets</th></tr>' + bsRows(d.assets) +
      "<tr><th colspan=\"2\">Total Assets</th><th class=\"num\">" + esc(d.total_assets_formatted) + "</th></tr>" +
      '<tr><th colspan="3">Liabilities</th></tr>' + bsRows(d.liabilities) +
      "<tr><th colspan=\"2\">Total Liabilities</th><th class=\"num\">" + esc(d.total_liabilities_formatted) + "</th></tr>" +
      '<tr><th colspan="3">Equity &amp; Virtual Close</th></tr>' + bsRows(d.posted_equity) +
      "<tr><td>—</td><td>Prior Years Retained Earnings (&lt; " + esc(d.fiscal_year_start) + ')</td><td class="num">' + esc(d.prior_years_retained_earnings_formatted) + "</td></tr>" +
      "<tr><td>—</td><td>Current Year Net Income</td><td class=\"num\">" + esc(d.current_year_net_income_formatted) + "</td></tr>" +
      "<tr><th colspan=\"2\">Total Liabilities &amp; Equity</th><th class=\"num\">" + esc(d.total_liabilities_and_equity_formatted) + "</th></tr>" +
      "</tbody></table>";
  }

  function renderTrialBalance(tb) {
    let html = '<div class="card-head"><h2>Trial Balance</h2><span class="' + (tb.balanced ? "badge-ok" : "badge-err") + '">' + (tb.balanced ? "BALANCED" : "OUT OF BALANCE") + "</span></div>" +
      "<table><thead><tr><th>Code</th><th>Account</th><th class=\"num\">Debit</th><th class=\"num\">Credit</th></tr></thead><tbody>";
    (tb.accounts || []).forEach((a) => {
      html += '<tr class="clickable-row" data-drill-acct="' + esc(a.account_code) + '"><td><code>' + esc(a.account_code) + "</code></td><td>" + esc(a.account_name) + "</td>" +
        '<td class="num">' + (a.debit_balance ? esc("$" + Number(a.debit_balance).toLocaleString("en-US", { minimumFractionDigits: 2 })) : "") + "</td>" +
        '<td class="num">' + (a.credit_balance ? esc("$" + Number(a.credit_balance).toLocaleString("en-US", { minimumFractionDigits: 2 })) : "") + "</td></tr>";
    });
    html += "<tr><th colspan=\"2\">TOTAL</th><th class=\"num\">" + esc("$" + Number(tb.total_debit || 0).toLocaleString("en-US", { minimumFractionDigits: 2 })) +
      "</th><th class=\"num\">" + esc("$" + Number(tb.total_credit || 0).toLocaleString("en-US", { minimumFractionDigits: 2 })) + "</th></tr></tbody></table>";
    $("report-output-container").innerHTML = html;
  }

  async function openGlDrilldown(opts) {
    if (!STATE.activeSlug) return;
    const ty = $("report-year").value || "2026";
    let url = "/api/smb/reports/gl?slug=" + encodeURIComponent(STATE.activeSlug) +
      "&start_date=" + encodeURIComponent(ty + "-01-01") +
      "&end_date=" + encodeURIComponent(ty + "-12-31");
    if (opts.accountCode) url += "&account_code=" + encodeURIComponent(opts.accountCode);
    if (opts.taxLine) url += "&tax_line=" + encodeURIComponent(opts.taxLine);
    $("gl-modal-body").innerHTML = '<p class="hint">Loading General Ledger lines...</p>';
    openModal("modal-gl");
    try {
      const d = await api(url);
      let html = "<p class=\"hint\">Entries: " + esc(d.entry_count) + " · Lines: " + esc(d.line_count) + " · Net: <strong>" + esc(d.net_formatted) + "</strong></p>";
      if (!d.lines.length) {
        html += '<p class="hint">No posted GL lines found for this selection.</p>';
      } else {
        html += "<table><thead><tr><th>JE</th><th>Date</th><th>Account</th><th>Description / Source</th><th>Vendor</th><th class=\"num\">Debit</th><th class=\"num\">Credit</th></tr></thead><tbody>";
        d.lines.forEach((l) => {
          html += "<tr><td>#" + esc(l.entry_id) + "</td><td>" + esc(l.entry_date) + "</td><td><code>" + esc(l.account_code) + "</code></td>" +
            "<td>" + esc(l.description) + (l.raw_description ? '<div class="reason-sub">CSV: ' + esc(l.raw_description) + "</div>" : "") + "</td>" +
            "<td>" + esc(l.vendor_name || "—") + "</td>" +
            '<td class="num">' + (l.debit_cents ? esc(l.debit_formatted) : "") + "</td>" +
            '<td class="num">' + (l.credit_cents ? esc(l.credit_formatted) : "") + "</td></tr>";
        });
        html += "</tbody></table>";
      }
      $("gl-modal-body").innerHTML = html;
    } catch (err) {
      $("gl-modal-body").innerHTML = '<div class="banner banner-err">' + esc(err.message) + "</div>";
    }
  }

  // ==================== TAB 5: 1099s & TAX PLANNER ====================

  async function loadTaxTab() {
    if (!STATE.activeSlug) return;
    await Promise.all([load1099Worksheet(), loadVendors(), load1040Es()]);
  }

  async function load1099Worksheet() {
    if (!STATE.activeSlug) return;
    const ty = $("tax-1099-year").value || "2026";
    try {
      const d = await api("/api/smb/reports/1099-nec?slug=" + encodeURIComponent(STATE.activeSlug) + "&tax_year=" + encodeURIComponent(ty));
      const s = d.summary || {};
      let html = '<div class="banner banner-info">' + esc(d.notice) + " · Threshold: <strong>" + esc(d.threshold_formatted) + "</strong> (" + esc(d.authority) + ")</div>" +
        '<div class="status-bar mb-10">' +
        '<span class="badge-info">Requires 1099-NEC: ' + esc(s.requires_1099_nec_count || 0) + "</span>" +
        '<span class="badge-warn">W-9 Chase: ' + esc(s.w9_chase_count || 0) + "</span>" +
        '<span class="badge-muted">Unmapped Payees: ' + esc(s.unmapped_payees_count || 0) + "</span>" +
        '<span class="badge-ok">Reportable Rail: ' + esc(s.total_reportable_rail_formatted || "$0.00") + "</span>" +
        "</div>";

      if (d.w9_chase_list && d.w9_chase_list.length) {
        html += "<h3>W-9 Chase List</h3><table><thead><tr><th>Vendor</th><th>Priority</th><th>W-9</th><th class=\"num\">Reportable</th></tr></thead><tbody>" +
          d.w9_chase_list.map((w) =>
            "<tr><td><strong>" + esc(w.vendor_name) + '</strong><div class="reason-sub">' + esc(w.reason) + "</div></td>" +
            '<td><span class="' + (w.priority === "HIGH" ? "badge-err" : "badge-warn") + '">' + esc(w.priority) + "</span></td>" +
            "<td>" + esc(w.w9_status) + '</td><td class="num">' + esc(w.reportable_rail_formatted) + "</td></tr>"
          ).join("") + "</tbody></table>";
      }

      if (d.vendors && d.vendors.length) {
        html += "<h3>Vendor 1099 Summary</h3><table><thead><tr><th>Vendor</th><th>Class</th><th>W-9</th><th class=\"num\">Reportable</th><th class=\"num\">Card/TPSO Excl</th><th>1099-NEC?</th></tr></thead><tbody>" +
          d.vendors.map((v) =>
            "<tr><td>" + esc(v.vendor_name) + "</td><td><code>" + esc(v.tax_classification) + "</code></td><td>" + esc(v.w9_status) + "</td>" +
            '<td class="num">' + esc(v.reportable_rail_formatted) + '</td><td class="num">' + esc(v.excluded_card_or_tpso_formatted) + "</td>" +
            "<td>" + (v.requires_1099_nec ? '<span class="badge-warn">YES</span>' : '<span class="badge-muted">No</span>') + "</td></tr>"
          ).join("") + "</tbody></table>";
      } else {
        html += '<p class="hint">No posted 1099-tracked vendor payments in TY' + esc(ty) + ".</p>";
      }

      if (d.unmapped_payees && d.unmapped_payees.length) {
        html += "<h3>Unmapped 1099-Tracked Payees</h3><table><thead><tr><th>Payee</th><th class=\"num\">Reportable</th><th>Note</th></tr></thead><tbody>" +
          d.unmapped_payees.map((u) => "<tr><td>" + esc(u.payee) + '</td><td class="num">' + esc(u.reportable_rail_formatted) + "</td><td>" + esc(u.note) + "</td></tr>").join("") +
          "</tbody></table>";
      }
      $("tax-1099-output").innerHTML = html;
    } catch (err) {
      $("tax-1099-output").innerHTML = '<div class="banner banner-err">' + esc(err.message) + "</div>";
    }
  }

  async function loadVendors() {
    if (!STATE.activeSlug) return;
    try {
      const d = await api("/api/smb/vendors?slug=" + encodeURIComponent(STATE.activeSlug));
      const rows = d.vendors || [];
      if (!rows.length) {
        $("vendors-list").innerHTML = '<p class="hint">No vendors saved yet.</p>';
        return;
      }
      let html = "<table><thead><tr><th>Vendor</th><th>Class</th><th>W-9</th><th>TIN-4</th></tr></thead><tbody>";
      rows.forEach((v) => {
        html += "<tr><td><strong>" + esc(v.name) + "</strong></td><td><code>" + esc(v.tax_classification) + "</code></td><td>" + esc(v.w9_status) + "</td><td>" + esc(v.tin_last4 || "—") + "</td></tr>";
      });
      html += "</tbody></table>";
      $("vendors-list").innerHTML = html;
    } catch (err) {
      $("vendors-list").innerHTML = '<div class="banner banner-err">' + esc(err.message) + "</div>";
    }
  }

  async function load1040Es() {
    if (!STATE.activeSlug) return;
    const ty = $("tax-1099-year").value || "2026";
    const ann = ($("tp-ann").value || "1").trim();
    try {
      const d = await api("/api/smb/reports/1040-es?slug=" + encodeURIComponent(STATE.activeSlug) + "&tax_year=" + encodeURIComponent(ty) + "&annualization_factor=" + encodeURIComponent(ann));
      let html = "<table><tbody>" +
        "<tr><td>Projected Schedule C Profit</td><td class=\"num\">" + esc(d.projected_schedule_c_profit_formatted) + "</td></tr>" +
        "<tr><td>Self-Employment Tax (Schedule SE)</td><td class=\"num\">" + esc(d.se_tax_formatted) + "</td></tr>" +
        "<tr><td>QBI Deduction (§ 199A)</td><td class=\"num\">" + esc(d.qbi_deduction_formatted) + "</td></tr>" +
        "<tr><td>Ordinary Income Tax (1040)</td><td class=\"num\">" + esc(d.ordinary_income_tax_formatted) + "</td></tr>" +
        "<tr><th>Projected Total Federal Tax</th><th class=\"num\">" + esc(d.projected_total_federal_tax_formatted) + "</th></tr>" +
        "<tr><td>90% Current-Year Target</td><td class=\"num\">" + esc(d.current_year_90pct_target_formatted) + "</td></tr>" +
        "<tr><td>Prior-Year Safe Harbor (" + esc(d.prior_year_safe_harbor_pct) + ")</td><td class=\"num\">" + esc(d.prior_year_safe_harbor_formatted) + "</td></tr>" +
        "<tr><th>Required Annual Payment (" + esc(d.binding_safe_harbor) + ")</th><th class=\"num\">" + esc(d.required_annual_payment_formatted) + "</th></tr>" +
        "<tr><th>Quarterly Installment (÷ 4)</th><th class=\"num\">" + esc(d.quarterly_installment_formatted) + "</th></tr>" +
        "<tr><td>Remaining Due (after payments made)</td><td class=\"num\">" + esc(d.remaining_due_formatted) + "</td></tr>" +
        "</tbody></table>" +
        '<p class="hint mt-10">' + esc((d.scope_limitations || []).join(" ")) + "</p>";
      $("tax-1040es-output").innerHTML = html;
    } catch (err) {
      $("tax-1040es-output").innerHTML = '<div class="banner banner-err">' + esc(err.message) + "</div>";
    }
  }

  async function buildPacket() {
    if (!STATE.activeSlug) return;
    const ty = parseInt($("packet-year").value || "2026", 10);
    $("packet-status-box").innerHTML = '<p class="hint">Building deterministic CPA workpaper packet...</p>';
    try {
      const res = await api("/api/smb/packet", { slug: STATE.activeSlug, tax_year: ty });
      const b = res.blockers || {};
      $("btn-download-packet").classList.remove("hidden");
      $("packet-status-box").innerHTML =
        '<div class="banner banner-ok">Built ' + esc(res.file_count) + " files (" + esc(res.byte_size) + " bytes) · SHA-256: <code>" + esc(String(res.packet_sha256).slice(0, 16)) + "</code></div>" +
        '<div class="status-bar">' +
        '<span class="badge-ok">Chain: ' + (res.chain_valid ? "Verified" : "Invalid") + "</span>" +
        '<span class="badge-muted">Needs Review: ' + esc(b.needs_review_count || 0) + "</span>" +
        '<span class="badge-muted">Unreconciled: ' + esc(b.unreconciled_batches_count || 0) + "</span>" +
        '<span class="badge-muted">Missing W-9: ' + esc(b.missing_w9_1099_count || 0) + "</span>" +
        "</div>";
    } catch (err) {
      $("packet-status-box").innerHTML = '<div class="banner banner-err">' + esc(err.message) + "</div>";
    }
  }

  async function downloadPacket() {
    if (!STATE.activeSlug) return;
    const ty = $("packet-year").value || "2026";
    try {
      const resp = await fetch(
        "/api/smb/packet/download?slug=" + encodeURIComponent(STATE.activeSlug) + "&tax_year=" + encodeURIComponent(ty),
        { headers: { "X-LocalCPA-Token": SESSION_TOKEN } }
      );
      if (!resp.ok) {
        const errObj = await resp.json().catch(() => ({ error: "HTTP " + resp.status }));
        throw new Error(errObj.error || "Download failed");
      }
      const blob = await resp.blob();
      await saveBlobFile(blob, STATE.activeSlug + "_ty" + ty + "_cpa_packet.zip");
    } catch (err) {
      showBanner("Packet download failed: " + err.message, "err");
    }
  }

  async function downloadWorkpapersXlsx(explicitTaxYear) {
    if (!STATE.activeSlug) return;
    const ty = String(
      explicitTaxYear ||
      ($("packet-year") && $("packet-year").value) ||
      ($("report-year") && $("report-year").value) ||
      "2026"
    );
    try {
      const resp = await fetch(
        "/api/smb/reports/workpapers.xlsx?slug=" + encodeURIComponent(STATE.activeSlug) + "&tax_year=" + encodeURIComponent(ty),
        { headers: { "X-LocalCPA-Token": SESSION_TOKEN } }
      );
      if (!resp.ok) {
        const errObj = await resp.json().catch(() => ({ error: "HTTP " + resp.status }));
        throw new Error(errObj.error || "Excel export failed");
      }
      const blob = await resp.blob();
      await saveBlobFile(blob, STATE.activeSlug + "_ty" + ty + "_workpapers.xlsx");
    } catch (err) {
      showBanner("Excel workpaper download failed: " + err.message, "err");
    }
  }

  async function loadSampleClient() {
    const demoSlug = "apex-plumbing-demo";
    const btns = Array.from(document.querySelectorAll('[data-action="seed-demo"]'));
    btns.forEach((b) => { b.disabled = true; });
    showBanner("Loading 12-month sample client (Apex Plumbing & Drain LLC)...", "info");
    try {
      const existing = STATE.workspaces.find((w) => w.slug === demoSlug);
      if (existing) {
        await selectWorkspace(demoSlug);
        showBanner("Opened sample client 'Apex Plumbing & Drain LLC' (" + demoSlug + ").", "ok");
        return;
      }
      const res = await api("/api/smb/seed-demo", { slug: demoSlug, overwrite: false });
      await loadFirmOverview();
      await selectWorkspace(res.slug);
      const nr = (res.counts_by_status && res.counts_by_status.needs_review) || 0;
      const ask = (res.counts_by_status && res.counts_by_status.ask_client) || 0;
      showBanner(
        "Loaded the fake sample client '" + res.display_name + "': " +
        res.batches_imported + " statements tied out to $0.00, and " + (nr + ask) + " items are waiting for your decision.",
        "ok"
      );
    } catch (err) {
      if (String(err.message || "").toLowerCase().includes("already exists")) {
        await loadFirmOverview();
        await selectWorkspace(demoSlug);
        showBanner("Opened existing sample client 'Apex Plumbing & Drain LLC' (" + demoSlug + ").", "ok");
      } else {
        showBanner("Failed to load sample client: " + err.message, "err");
      }
    } finally {
      btns.forEach((b) => { b.disabled = false; });
    }
  }

  // ==================== TAB 6: ASK (READ-ONLY) ====================

  function friendlyModelLabel(rawModel) {
    const s = String(rawModel || "").trim();
    if (!s) return "LocalCPA Assistant";
    const low = s.toLowerCase();
    if (low.includes("localcpa") || low.startsWith("tier1") || low.startsWith("tier2")) {
      if (low.includes("14b") || low.includes("35b") || low.includes("tier2") || low.includes("pro")) {
        return "LocalCPA Pro";
      }
      return "LocalCPA Assistant";
    }
    // Strip Hugging Face prefix, quantization suffixes, and .gguf extensions for third-party models
    let clean = s.replace(/^hf\.co\/[^/]+\//i, "").replace(/\.gguf$/i, "");
    clean = clean.split(":")[0].replace(/-(ud|q4|q5|q6|q8|iq4|mxfp4|gptq|seqgptq|intragptq|gguf).*$/i, "");
    if (clean.length > 26) clean = clean.slice(0, 24) + "…";
    return clean || "Offline Assistant";
  }

  function pickPreferredModel(models) {
    if (!models || !models.length) return "";
    const localCpaMatch = models.find((m) => {
      const low = String(m || "").toLowerCase();
      return low === "localcpa" || low === "localcpa-pro" || low.includes("localcpa");
    });
    if (localCpaMatch) return localCpaMatch;
    const preferredOrder = ["qwen3:8b", "qwen3:4b", "qwen3:14b", "qwen3", "llama3.1:8b", "llama3:8b"];
    for (const pref of preferredOrder) {
      const exact = models.find((m) => String(m).toLowerCase() === pref);
      if (exact) return exact;
    }
    const qwenMatch = models.find((m) => String(m).toLowerCase().startsWith("qwen3"));
    if (qwenMatch) return qwenMatch;
    return String(models[0]);
  }

  function renderOnboardingBar(mode) {
    const bar = $("llm-onboarding-bar");
    const txt = $("llm-onboarding-text");
    if (!bar || !txt) return;
    if (STATE.onboardingDismissed || mode === "ready") {
      bar.classList.add("hidden");
      return;
    }
    if (mode === "ollama_no_models") {
      txt.innerHTML =
        "<strong>Offline AI is turned on, but no model is downloaded yet.</strong> " +
        "Open <strong>Setup &amp; Connections</strong> for optional offline AI setup. " +
        "<em>Exact Math Mode (CSV tie-outs, guardrails, Schedule C, 1099-NEC, 1040-ES) works 100% right now without AI.</em>";
    } else {
      txt.innerHTML =
        "<strong>Optional offline AI is not turned on yet.</strong> " +
        "Open <strong>Setup &amp; Connections</strong> for optional offline AI setup. " +
        "<em>Exact Math Mode works immediately without AI.</em>";
    }
    bar.classList.remove("hidden");
  }

  function applyLocalAiAvailability(ready) {
    const isReady = Boolean(ready);
    const hasVoice = Boolean(STATE.voiceReady);
    STATE.llmReady = isReady;
    const hint = $("ag-ask-offline-hint");
    if (hint) hint.classList.toggle("hidden", isReady);
    const agCallout = $("agent-ai-callout");
    if (agCallout) {
      agCallout.classList.toggle("hidden", isReady || hasVoice || Boolean(STATE.aiCalloutDismissed));
    }
    const emptyBadge = $("empty-ai-badge");
    const emptyBtn = $("empty-btn-open-ai");
    if (emptyBadge) {
      emptyBadge.className = "paper-pill ok";
      emptyBadge.textContent = (isReady || hasVoice) ? "Active · 100% Offline" : "100% On This PC · IRC § 7216 Safe";
    }
    if (emptyBtn) {
      emptyBtn.textContent = (isReady || hasVoice) ? "Manage Local Bundle" : "Scan My PC & Get Bundle";
    }
    const pill = $("pill-ai-status");
    if (pill && !isReady && hasVoice) {
      pill.className = "pill pill-ok pill-btn";
      pill.textContent = "Offline Voice: Ready";
      pill.title = "Offline Voice Notes active — click to manage or add Offline Accounting Q&A / Claude / Grok";
    }
    const askInp = $("ag-ask-input");
    if (askInp) {
      askInp.disabled = !(isReady || hasVoice);
      askInp.placeholder = (!isReady && hasVoice)
        ? "Speak or upload a voice memo above to transcribe an editable draft..."
        : "Ask about profit, 1099s, or flagged transactions...";
    }
    ["ag-ask-send", "ag-btn-ai-classify"].forEach((id) => {
      const el = $(id);
      if (el) el.disabled = !isReady;
    });
    document.querySelectorAll(".ag-chip").forEach((chip) => {
      chip.disabled = !isReady;
    });
  }

  async function detectLlms() {
    try {
      const res = await api("/api/llms");
      const endpoints = res.endpoints || [];
      STATE.llmEndpoints = endpoints;
      const el = $("llm-detected");
      const pill = $("pill-ai-status");

      // Collect all unique installed models across endpoints
      const allModels = [];
      const seen = new Set();
      endpoints.forEach((ep) => {
        (ep.models || []).forEach((m) => {
          const clean = String(m || "").trim();
          if (clean && !seen.has(clean)) {
            seen.add(clean);
            allModels.push(clean);
          }
        });
      });
      STATE.detectedModels = allModels;

      const datalist = $("detected-llm-models");
      if (datalist) {
        datalist.innerHTML = allModels.map((m) => '<option value="' + esc(m) + '"></option>').join("");
      }

      if (endpoints.length) {
        const epWithModels = endpoints.find((e) => e.models && e.models.length) || endpoints[0];
        $("llm-url").value = epWithModels.base_url;
        $("classify-llm-url").value = epWithModels.base_url;

        const bestModel = pickPreferredModel(epWithModels.models || allModels);
        if (bestModel) {
          $("llm-model").value = bestModel;
          $("classify-llm-model").value = bestModel;
          const niceLabel = friendlyModelLabel(bestModel);
          el.innerHTML =
            '<span class="badge-ok">OFFLINE AI READY · ' + esc(niceLabel) + "</span> " +
            '<span class="hint">Running privately on this computer (zero uploads).</span>';
          pill.className = "pill pill-ok pill-btn";
          pill.textContent = "Offline AI: Ready";
          pill.title = niceLabel + " (" + bestModel + ") — click to manage Offline AI & Voice Notes";
          renderOnboardingBar("ready");
          applyLocalAiAvailability(true);
        } else {
          const names = endpoints.map((e) => e.name).join(", ");
          el.innerHTML =
            '<span class="badge-warn">ONLINE (0 MODELS): ' + esc(names) + "</span> " +
            '<span class="hint">Click Setup &amp; Connections above to finish 1-click Offline AI setup.</span>';
          pill.className = "pill pill-ai-cta pill-btn";
          pill.textContent = "+ Finish AI Setup";
          renderOnboardingBar("ollama_no_models");
          applyLocalAiAvailability(false);
        }
      } else {
        el.textContent = "No local LLM detected on localhost yet (Exact Math Mode works 100% without an LLM).";
        pill.className = "pill pill-ai-cta pill-btn";
        pill.textContent = "+ Set Up AI (Local or Claude/Grok)";
        renderOnboardingBar("offline");
        applyLocalAiAvailability(false);
      }
    } catch (_err) {
      applyLocalAiAvailability(false);
    }
  }

  // ==================== TAB 7: INSTITUTIONAL / ADVANCED ====================

  async function initCalcTab() {
    try {
      const data = await api("/api/calc/list");
      const sel = $("calc-op");
      sel.innerHTML = "";
      (data.tools || []).forEach((t) => {
        STATE.calcMeta[t.name] = t;
        const o = document.createElement("option");
        o.value = t.name;
        o.textContent = t.name;
        sel.appendChild(o);
      });
      sel.dispatchEvent(new Event("change"));
    } catch (err) {
      showBanner("Failed to load calculators: " + err.message, "err");
    }
  }

  async function ledgerInit(template) {
    try {
      const res = await api("/api/ledger/init", { template });
      $("ledger-status").innerHTML = '<span class="badge-ok">INITIALIZED: ' + esc(res.template) + " (" + esc(res.funds) + " funds, " + esc(res.accounts) + " accounts)</span>";
      await refreshAdvLedger();
    } catch (err) {
      $("ledger-status").innerHTML = '<span class="badge-err">' + esc(err.message) + "</span>";
    }
  }

  async function refreshAdvLedger() {
    try {
      const data = await api("/api/ledger/summary");
      const c = data.chain;
      const tb = data.trial_balance;
      $("ledger-status").innerHTML =
        (c.valid
          ? '<span class="badge-ok">HASH CHAIN VERIFIED (' + esc(c.entries_verified) + " entries · " + esc(String(c.head_hash).slice(0, 14)) + ")</span>"
          : '<span class="badge-err">CHAIN ERROR: ' + esc(c.error) + "</span>") +
        " " +
        (tb.balanced ? '<span class="badge-ok">TRIAL BALANCE TIED</span>' : '<span class="badge-err">OUT OF BALANCE</span>');

      let html = "<table><thead><tr><th>Code</th><th>Account</th><th class=\"num\">Debit</th><th class=\"num\">Credit</th></tr></thead><tbody>";
      (tb.accounts || []).forEach((a) => {
        html += "<tr><td>" + esc(a.account_code) + "</td><td>" + esc(a.account_name) + "</td>" +
          '<td class="num">' + (a.debit_balance ? "$" + Number(a.debit_balance).toLocaleString("en-US", { minimumFractionDigits: 2 }) : "") + "</td>" +
          '<td class="num">' + (a.credit_balance ? "$" + Number(a.credit_balance).toLocaleString("en-US", { minimumFractionDigits: 2 }) : "") + "</td></tr>";
      });
      html += "<tr><th colspan=\"2\">TOTAL</th><th class=\"num\">$" + Number(tb.total_debit || 0).toLocaleString("en-US", { minimumFractionDigits: 2 }) +
        "</th><th class=\"num\">$" + Number(tb.total_credit || 0).toLocaleString("en-US", { minimumFractionDigits: 2 }) + "</th></tr></tbody></table>";
      $("tb-container").innerHTML = html;
    } catch (err) {
      $("ledger-status").innerHTML = '<span class="badge-err">' + esc(err.message) + "</span>";
    }
  }

  async function exportAdvLedger(format) {
    try {
      const res = await api("/api/ledger/export?format=" + encodeURIComponent(format));
      const pre = $("ledger-export-out");
      pre.classList.remove("hidden");
      pre.textContent = res.content;
    } catch (err) {
      $("ledger-status").innerHTML = '<span class="badge-err">Export failed: ' + esc(err.message) + "</span>";
    }
  }

  async function loadRagStats() {
    try {
      const st = await api("/api/rag/stats");
      $("rag-stats").textContent = st.exists
        ? "Index ready: " + st.documents + " documents, " + st.chunks + " chunks (" + st.db + ")"
        : "No index built yet. Run: localcpa rag fetch-public --html-only";
    } catch (err) {
      $("rag-stats").textContent = "RAG stats error: " + err.message;
    }
  }

  // ==================== EVENT WIRING ====================

  function bindEvents() {
    // Primary nav tabs
    document.querySelectorAll(".nav-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        hideBanner();
        switchTab(btn.dataset.tab);
      });
    });

    // Client switcher
    $("client-switcher").addEventListener("change", (e) => {
      selectWorkspace(e.target.value);
    });

    // Firm overview click row
    $("firm-clients-table").addEventListener("click", (e) => {
      const tr = e.target.closest("tr[data-select-slug]");
      if (tr) {
        selectWorkspace(tr.dataset.selectSlug);
      }
    });

    $("btn-refresh-firm").addEventListener("click", loadFirmOverview);

    // 1-Click Sample Client Demo loader (delegated across Firm Overview + empty states)
    document.addEventListener("click", (e) => {
      const demoBtn = e.target.closest('button[data-action="seed-demo"]');
      if (demoBtn) {
        loadSampleClient();
      }
    });

    // Dismissible Local AI onboarding helper bar
    $("btn-dismiss-onboarding").addEventListener("click", () => {
      STATE.onboardingDismissed = true;
      $("llm-onboarding-bar").classList.add("hidden");
    });

    // Prompt starter chips & Cmd/Ctrl+Enter on Tab 6 (Ask)
    $("tab-ask").addEventListener("click", async (e) => {
      const chip = e.target.closest("button.chip-btn[data-prompt]");
      if (!chip) return;
      const promptText = chip.dataset.prompt || "";
      const input = $("chat-input");
      input.value = promptText;
      if (!STATE.activeSlug) {
        await loadSampleClient();
      }
      const autoSend = $("chat-auto-send-chip") ? $("chat-auto-send-chip").checked : false;
      const sendBtn = $("chat-send");
      if (autoSend && sendBtn && !sendBtn.disabled) {
        sendBtn.click();
      } else {
        input.focus();
      }
    });
    $("chat-input").addEventListener("keydown", (e) => {
      if ((e.metaKey || e.ctrlKey) && e.key === "Enter") {
        e.preventDefault();
        const sendBtn = $("chat-send");
        if (sendBtn && !sendBtn.disabled) sendBtn.click();
      }
    });

    // New client modal triggers
    ["btn-open-new-client", "btn-firm-new-client", "btn-review-new-client"].forEach((id) => {
      $(id).addEventListener("click", () => {
        setInlineError("nc-error", "");
        openModal("modal-new-client");
      });
    });

    // Close modals
    document.querySelectorAll("[data-close-modal]").forEach((btn) => {
      btn.addEventListener("click", () => closeModal(btn.dataset.closeModal));
    });

    // Create new client workspace
    $("form-new-client").addEventListener("submit", async (e) => {
      e.preventDefault();
      setInlineError("nc-error", "");
      try {
        const res = await api("/api/smb/workspaces", {
          slug: $("nc-slug").value.trim(),
          display_name: $("nc-name").value.trim(),
          template: $("nc-template") ? $("nc-template").value : "schedule-c-cash",
          tax_year: parseInt($("nc-year").value, 10),
          filing_status: $("nc-status").value,
          industry: $("nc-industry").value.trim(),
          ein_last4: $("nc-ein").value.trim(),
          seed_default_bank: true,
        });
        closeModal("modal-new-client");
        $("form-new-client").reset();
        $("nc-year").value = "2026";
        await loadFirmOverview();
        await selectWorkspace(res.slug);
        showBanner("Created workspace '" + res.display_name + "' (" + res.slug + ").", "ok");
      } catch (err) {
        setInlineError("nc-error", err.message);
      }
    });

    // Period lock form
    $("form-period-lock").addEventListener("submit", async (e) => {
      e.preventDefault();
      if (!STATE.activeSlug) return;
      try {
        const res = await api("/api/smb/period-lock", {
          slug: STATE.activeSlug,
          event_type: $("lock-type").value,
          lock_through_date: $("lock-through").value,
          reason: $("lock-reason").value.trim(),
        });
        showBanner("Recorded " + res.event_type + " through " + res.lock_through_date + ".", "ok");
        await selectWorkspace(STATE.activeSlug);
        await loadFirmOverview();
      } catch (err) {
        showBanner("Period lock failed: " + err.message, "err");
      }
    });

    // Add bank account form toggle & submit
    $("btn-toggle-add-acct").addEventListener("click", () => {
      $("form-add-bank-account").classList.toggle("hidden");
    });
    $("btn-cancel-add-acct").addEventListener("click", () => {
      $("form-add-bank-account").classList.add("hidden");
    });
    $("form-add-bank-account").addEventListener("submit", async (e) => {
      e.preventDefault();
      if (!STATE.activeSlug) return;
      try {
        const openingCents = parseDollarsToCents($("ba-opening").value || "0") || 0;
        await api("/api/smb/bank-accounts", {
          slug: STATE.activeSlug,
          account_code: $("ba-code").value.trim(),
          account_name: $("ba-name").value.trim() || null,
          institution: $("ba-inst").value.trim(),
          last4: $("ba-last4").value.trim(),
          kind: $("ba-kind").value,
          sign_convention: $("ba-sign").value,
          opening_balance_cents: openingCents,
          opening_date: $("ba-opening-date").value || null,
        });
        $("form-add-bank-account").classList.add("hidden");
        showBanner("Added bank/card account " + $("ba-code").value.trim() + ".", "ok");
        await selectWorkspace(STATE.activeSlug);
      } catch (err) {
        showBanner("Add account failed: " + err.message, "err");
      }
    });

    // CSV Dropzone & Upload
    const dz = $("csv-dropzone");
    const fileInput = $("csv-file-input");
    dz.addEventListener("click", () => fileInput.click());
    dz.addEventListener("dragover", (e) => { e.preventDefault(); dz.classList.add("drag-over"); });
    dz.addEventListener("dragleave", () => dz.classList.remove("drag-over"));
    dz.addEventListener("drop", (e) => {
      e.preventDefault();
      dz.classList.remove("drag-over");
      if (e.dataTransfer.files && e.dataTransfer.files[0]) {
        STATE.selectedCsvFile = e.dataTransfer.files[0];
        $("csv-file-label").textContent = "Selected: " + STATE.selectedCsvFile.name + " (" + STATE.selectedCsvFile.size + " bytes)";
      }
    });
    fileInput.addEventListener("change", () => {
      if (fileInput.files && fileInput.files[0]) {
        STATE.selectedCsvFile = fileInput.files[0];
        $("csv-file-label").textContent = "Selected: " + STATE.selectedCsvFile.name + " (" + STATE.selectedCsvFile.size + " bytes)";
      }
    });

    $("form-import-csv").addEventListener("submit", async (e) => {
      e.preventDefault();
      if (!STATE.activeSlug) return;
      const banner = $("import-tieout-banner");
      banner.classList.add("hidden");
      try {
        if (!STATE.selectedCsvFile) throw new Error("Choose or drop a CSV or digital PDF file first.");
        const baId = $("csv-bank-account").value;
        if (!baId) throw new Error("Select a bank/card account first.");
        const fileName = STATE.selectedCsvFile.name || "statement.csv";
        const isPdf = fileName.toLowerCase().endsWith(".pdf") || STATE.selectedCsvFile.type === "application/pdf";
        const params = new URLSearchParams({
          slug: STATE.activeSlug,
          bank_account_id: baId,
          filename: fileName,
        });
        const oCents = parseDollarsToCents($("csv-opening").value);
        const cCents = parseDollarsToCents($("csv-closing").value);
        if (oCents != null) params.set("opening_cents", String(oCents));
        if (cCents != null) params.set("closing_cents", String(cCents));
        if ($("csv-start").value) params.set("period_start", $("csv-start").value);
        if ($("csv-end").value) params.set("period_end", $("csv-end").value);
        if (!isPdf && $("csv-preset") && $("csv-preset").value) {
          params.set("csv_preset", $("csv-preset").value);
        }

        const endpoint = isPdf ? "/api/smb/import-pdf?" : "/api/smb/import-csv?";
        const resp = await fetch(endpoint + params.toString(), {
          method: "POST",
          headers: {
            "X-LocalCPA-Token": SESSION_TOKEN,
            "Content-Type": isPdf ? "application/pdf" : "text/csv",
          },
          body: STATE.selectedCsvFile,
        });
        const res = await resp.json();
        if (!resp.ok) throw new Error(res.error || "HTTP " + resp.status);

        const tied = Boolean(res.reconciled_tie_out);
        const pairedCnt = res.transfer_pairing ? Number(res.transfer_pairing.paired_count || 0) : 0;
        const skippedUnsettled = Number(res.skipped_non_posted_rows || 0);
        const fmtTag = res.detected_format ? " · Format: " + res.detected_format : "";
        banner.className = "banner " + (tied ? "banner-ok" : "banner-warn") + " mt-10";
        banner.textContent =
          "Imported " + res.rows_inserted + " rows (skipped " + res.cross_batch_duplicates_skipped + " cross-batch dups" +
          (skippedUnsettled ? ", " + skippedUnsettled + " pending/failed/summary" : "") +
          ", " + res.within_batch_repeats + " repeat charges)" + fmtTag + " · Tie-Out: " +
          (tied ? "$0.00 TIED" : "Variance " + fmtCents(res.variance_cents)) +
          " · Continuity: " + res.continuity_status +
          (pairedCnt ? " · Paired Transfers: " + pairedCnt : "");
        banner.classList.remove("hidden");

        STATE.selectedCsvFile = null;
        fileInput.value = "";
        $("csv-file-label").textContent = "Drop statement CSV here or click to browse (max 25 MiB)";
        await selectWorkspace(STATE.activeSlug);
        await loadReviewTab();
      } catch (err) {
        banner.className = "banner banner-err mt-10";
        banner.textContent = "Import failed: " + err.message;
        banner.classList.remove("hidden");
      }
    });

    // Receipt Drop & Exact-Cent Matching (v0.4.0)
    const rcptDrop = $("receipt-dropzone");
    const rcptInput = $("receipt-file-input");
    const rcptLabel = $("receipt-file-label");
    if (rcptDrop && rcptInput) {
      rcptDrop.addEventListener("click", () => rcptInput.click());
      rcptDrop.addEventListener("dragover", (e) => { e.preventDefault(); rcptDrop.classList.add("drag-over"); });
      rcptDrop.addEventListener("dragleave", () => rcptDrop.classList.remove("drag-over"));
      rcptDrop.addEventListener("drop", (e) => {
        e.preventDefault();
        rcptDrop.classList.remove("drag-over");
        if (e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files[0]) {
          STATE.selectedReceiptFile = e.dataTransfer.files[0];
          if (rcptLabel) rcptLabel.textContent = "Selected: " + STATE.selectedReceiptFile.name;
        }
      });
      rcptInput.addEventListener("change", () => {
        if (rcptInput.files && rcptInput.files[0]) {
          STATE.selectedReceiptFile = rcptInput.files[0];
          if (rcptLabel) rcptLabel.textContent = "Selected: " + STATE.selectedReceiptFile.name;
        }
      });
    }

    async function loadReceiptsAndMatches() {
      if (!STATE.activeSlug) return;
      const box = $("receipt-matches-container");
      if (!box) return;
      try {
        const matchRes = await api("/api/smb/receipts/match?slug=" + encodeURIComponent(STATE.activeSlug) + "&window_days=7");
        const listRes = await api("/api/smb/receipts?slug=" + encodeURIComponent(STATE.activeSlug));
        const receipts = listRes.receipts || [];
        const matchesById = {};
        (matchRes.matches || []).forEach((m) => { matchesById[m.receipt_id] = m.candidates || []; });
        if (!receipts.length) {
          box.innerHTML = '<p class="hint">No receipts uploaded yet for this workspace.</p>';
          return;
        }
        let html = '<table class="data-table"><thead><tr><th>Receipt</th><th>Amount</th><th>Date</th><th>Status / Exact-Cent Matches (±7d)</th></tr></thead><tbody>';
        receipts.forEach((r) => {
          const amtTxt = r.amount_cents != null ? fmtCents(r.amount_cents) : "—";
          let statusHtml = "";
          if (r.bank_txn_id != null || r.entry_id != null) {
            statusHtml = '<span class="badge badge-ok">Attached</span>' +
              (r.bank_txn_id != null ? " Txn #" + esc(r.bank_txn_id) : "") +
              (r.entry_id != null ? " · JE #" + esc(r.entry_id) : "");
          } else {
            const cands = matchesById[r.receipt_id] || [];
            if (!cands.length) {
              statusHtml = '<span class="hint">Unmatched (no exact-cent ±7d candidate)</span>';
            } else {
              statusHtml = cands.slice(0, 3).map((c) =>
                '<div class="mt-4">' +
                  '<button type="button" class="btn btn-sec btn-xs" data-action="attach-receipt" data-receipt-id="' + esc(r.receipt_id) + '" data-txn-id="' + esc(c.bank_txn_id) + '">Attach</button> ' +
                  '<span>' + esc(c.txn_date) + ' · ' + esc(c.raw_description) + ' (' + fmtCents(c.signed_cents) + (c.days_apart != null ? ', ±' + c.days_apart + 'd' : '') + ')</span>' +
                '</div>'
              ).join("");
            }
          }
          const isImage = r.mime_type === "image/png" || r.mime_type === "image/jpeg";
          const ocrBtn = isImage
            ? ' <button type="button" class="btn btn-sec btn-xs" data-action="ocr-receipt" data-receipt-id="' + esc(r.receipt_id) + '">Read Receipt (Offline)</button>'
            : "";
          html += '<tr><td>' + esc(r.filename) + ocrBtn + '</td><td class="num">' + amtTxt + '</td><td>' + esc(r.receipt_date || "—") + '</td><td>' + statusHtml + '</td></tr>';
        });
        html += "</tbody></table>";
        box.innerHTML = html;
      } catch (err) {
        box.innerHTML = '<p class="hint">Could not load receipts: ' + esc(err.message) + "</p>";
      }
    }

    if ($("btn-refresh-receipts")) {
      $("btn-refresh-receipts").addEventListener("click", loadReceiptsAndMatches);
    }

    if ($("receipt-matches-container")) {
      $("receipt-matches-container").addEventListener("click", async (e) => {
        const ocrBtn = e.target.closest('button[data-action="ocr-receipt"]');
        if (ocrBtn && STATE.activeSlug) {
          const banner = $("receipt-status-banner");
          if (banner) {
            banner.className = "banner banner-info mt-10";
            banner.textContent = "Running loopback-only Local Vision OCR on receipt #" + ocrBtn.dataset.receiptId + "...";
            banner.classList.remove("hidden");
          }
          try {
            const res = await api("/api/smb/receipts/ocr", {
              slug: STATE.activeSlug,
              receipt_id: parseInt(ocrBtn.dataset.receiptId, 10),
            });
            const ext = res.extracted || {};
            if (banner) {
              banner.className = "banner banner-ok mt-10";
              banner.textContent = "OCR (" + res.model + ") extracted: " + (ext.vendor_name || "Unknown vendor") + " · $" + (ext.total_amount || "—") + " · " + (ext.receipt_date || "no date") + ". Review matches below.";
              banner.classList.remove("hidden");
            }
            await loadReceiptsAndMatches();
          } catch (err) {
            if (banner) {
              banner.className = "banner banner-err mt-10";
              banner.textContent = "Local Vision OCR unavailable: " + err.message;
              banner.classList.remove("hidden");
            }
          }
          return;
        }
        const btn = e.target.closest('button[data-action="attach-receipt"]');
        if (!btn || !STATE.activeSlug) return;
        const banner = $("receipt-status-banner");
        try {
          await api("/api/smb/receipts/attach", {
            slug: STATE.activeSlug,
            receipt_id: parseInt(btn.dataset.receiptId, 10),
            bank_txn_id: parseInt(btn.dataset.txnId, 10),
          });
          if (banner) {
            banner.className = "banner banner-ok mt-10";
            banner.textContent = "Receipt #" + btn.dataset.receiptId + " attached to bank_txn #" + btn.dataset.txnId + ".";
            banner.classList.remove("hidden");
          }
          await loadReceiptsAndMatches();
        } catch (err) {
          if (banner) {
            banner.className = "banner banner-err mt-10";
            banner.textContent = "Attach failed: " + err.message;
            banner.classList.remove("hidden");
          }
        }
      });
    }

    if ($("form-upload-receipt")) {
      $("form-upload-receipt").addEventListener("submit", async (e) => {
        e.preventDefault();
        if (!STATE.activeSlug) return;
        const banner = $("receipt-status-banner");
        if (banner) banner.classList.add("hidden");
        try {
          if (!STATE.selectedReceiptFile) throw new Error("Choose or drop a receipt file (PDF/PNG/JPG) first.");
          const fname = STATE.selectedReceiptFile.name || "receipt.pdf";
          const params = new URLSearchParams({ slug: STATE.activeSlug, filename: fname });
          const amtCents = parseDollarsToCents($("receipt-amount").value);
          if (amtCents != null) params.set("amount_cents", String(amtCents));
          if ($("receipt-date").value) params.set("receipt_date", $("receipt-date").value);
          if ($("receipt-vendor").value.trim()) params.set("vendor_hint", $("receipt-vendor").value.trim());
          if ($("receipt-txn-id").value.trim()) params.set("bank_txn_id", $("receipt-txn-id").value.trim());

          const ctype = STATE.selectedReceiptFile.type || "application/octet-stream";
          const resp = await fetch("/api/smb/receipts/upload?" + params.toString(), {
            method: "POST",
            headers: {
              "X-LocalCPA-Token": SESSION_TOKEN,
              "Content-Type": ctype,
            },
            body: STATE.selectedReceiptFile,
          });
          const res = await resp.json();
          if (!resp.ok) throw new Error(res.error || "HTTP " + resp.status);
          if (banner) {
            banner.className = "banner banner-ok mt-10";
            banner.textContent = "Uploaded receipt #" + res.receipt_id + " (" + fname + ")." +
              (res.bank_txn_id != null ? " Attached to Txn #" + res.bank_txn_id + "." : " Showing exact-cent ±7d match suggestions below.");
            banner.classList.remove("hidden");
          }
          STATE.selectedReceiptFile = null;
          if (rcptInput) rcptInput.value = "";
          if (rcptLabel) rcptLabel.textContent = "Drop receipt (PDF / PNG / JPG) here or click to browse (max 25 MiB)";
          await loadReceiptsAndMatches();
        } catch (err) {
          if (banner) {
            banner.className = "banner banner-err mt-10";
            banner.textContent = "Receipt upload failed: " + err.message;
            banner.classList.remove("hidden");
          }
        }
      });
    }

    // Review queue filters & actions
    $("queue-status-filter").addEventListener("change", loadReviewTab);
    $("queue-acct-filter").addEventListener("change", loadReviewTab);
    $("queue-search").addEventListener("input", renderReviewQueue);

    $("review-queue-container").addEventListener("click", (e) => {
      const btn = e.target.closest("button[data-action]");
      if (btn) {
        const act = btn.dataset.action;
        if (act === "toggle-routine") {
          STATE.routineCollapsed = !STATE.routineCollapsed;
          renderReviewQueue();
          return;
        }
        if (act === "bulk-approve-routine") {
          const bulkBtn = $("btn-bulk-accept");
          if (bulkBtn) bulkBtn.click();
          return;
        }
        if (btn.dataset.groupIdx != null) {
          const idx = parseInt(btn.dataset.groupIdx, 10);
          STATE.selectedGroupIdx = idx;
          const grp = STATE.visibleGroups[idx];
          if (act === "toggle-expand") {
            const k = grp.norm_payee + "|" + grp.status;
            if (STATE.expandedGroups.has(k)) STATE.expandedGroups.delete(k);
            else STATE.expandedGroups.add(k);
            renderReviewQueue();
          } else if (act === "approve-group") {
            approveGroup(grp);
          } else if (act === "rule-group") {
            openRuleModal(grp);
          } else if (act === "draw-group") {
            markGroupDraw(grp);
          } else if (act === "xfer-group") {
            markTransferForTxns(grp.transactions || []);
          } else if (act === "split-group") {
            if (grp.transactions && grp.transactions[0]) openSplitModal(grp.transactions[0]);
          } else if (act === "ask-group") {
            openAskModal(grp.bank_txn_ids, grp.norm_payee);
          }
          return;
        }
        if (btn.dataset.txnId != null) {
          const txn = findTxnById(btn.dataset.txnId);
          if (!txn) return;
          if (act === "split-txn") openSplitModal(txn);
          if (act === "xfer-txn") markTransferForTxns([txn]);
          if (act === "ask-txn") openAskModal([txn.bank_txn_id], "#" + txn.bank_txn_id);
          return;
        }
      }
      const row = e.target.closest("tr.group-row");
      if (row) {
        STATE.selectedGroupIdx = parseInt(row.dataset.groupIdx, 10);
        renderReviewQueue();
      }
    });

    const evPane = $("review-evidence-pane");
    if (evPane) {
      evPane.addEventListener("click", (e) => {
        const btn = e.target.closest("button[data-action='open-receipt-file']");
        if (!btn) return;
        openReceiptFile(btn.dataset.receiptId, btn.dataset.receiptFilename);
      });
    }

    $("btn-pair-transfers").addEventListener("click", async () => {
      if (!STATE.activeSlug) return;
      try {
        const res = await api("/api/smb/pair-transfers", { slug: STATE.activeSlug });
        showBanner("Transfer pairing complete: " + res.paired_count + " pair(s) matched.", "ok");
        await loadReviewTab();
      } catch (err) {
        setInlineError("queue-action-error", err.message);
      }
    });

    $("btn-bulk-accept").addEventListener("click", async () => {
      if (!STATE.activeSlug) return;
      setInlineError("queue-action-error", "");
      try {
        const baVal = $("queue-acct-filter").value;
        const res = await api("/api/smb/review/bulk-approve-safe", {
          slug: STATE.activeSlug,
          bank_account_id: baVal ? parseInt(baVal, 10) : null,
        });
        showBanner(
          "Bulk-approved " + res.approved_groups + " safe Rule/History group(s) (" + res.approved_txn_count + " txns). Skipped " + res.skipped_groups + " group(s) requiring human confirmation.",
          "ok"
        );
        await loadReviewTab();
      } catch (err) {
        setInlineError("queue-action-error", err.message);
      }
    });

    $("btn-run-classifier").addEventListener("click", async () => {
      if (!STATE.activeSlug) return;
      const btn = $("btn-run-classifier");
      const origLabel = btn.textContent;
      const modelName = $("classify-llm-model").value.trim() || "local model";
      const uncoveredCount = (STATE.visibleGroups || []).filter(
        (g) => g.status === "needs_review" && !g.suggested_account_code
      ).length || (STATE.visibleGroups || []).length;

      setInlineError("queue-action-error", "");
      btn.disabled = true;
      const t0 = Date.now();
      const updateClassifyTick = () => {
        const sec = ((Date.now() - t0) / 1000).toFixed(1);
        btn.textContent = "Classifying (" + sec + "s)...";
        showBanner(
          "Classifying uncovered payee groups locally with " + modelName +
          (uncoveredCount ? " (~" + uncoveredCount + " groups)" : "") +
          " · " + sec + "s elapsed...",
          "info"
        );
      };
      updateClassifyTick();
      const timerId = setInterval(updateClassifyTick, 200);

      try {
        const res = await api("/api/smb/classify", {
          slug: STATE.activeSlug,
          base_url: $("classify-llm-url").value.trim(),
          model: modelName,
          allow_private_lan: $("classify-allow-lan").checked,
        });
        const totalSec = ((Date.now() - t0) / 1000).toFixed(1);
        showBanner(
          "Local AI classified " + (res.groups_processed || 0) + " group(s) (" +
          (res.rows_updated || 0) + " rows, cache hits: " + (res.cache_hits || 0) +
          ") in " + totalSec + "s. Review each badge before approving.",
          "ok"
        );
        await loadReviewTab();
      } catch (err) {
        setInlineError("queue-action-error", "Local AI classifier failed: " + err.message);
      } finally {
        clearInterval(timerId);
        btn.disabled = false;
        btn.textContent = origLabel;
      }
    });

    $("btn-post-ready").addEventListener("click", async () => {
      if (!STATE.activeSlug) return;
      setInlineError("queue-action-error", "");
      try {
        const res = await api("/api/smb/post-ready", { slug: STATE.activeSlug });
        showBanner("Posted " + res.posted_entries + " hash-chained journal entries covering " + res.posted_txns + " bank line(s).", "ok");
        await selectWorkspace(STATE.activeSlug);
        await loadReviewTab();
      } catch (err) {
        setInlineError("queue-action-error", "Post failed: " + err.message);
      }
    });

    // Save Rule modal submit
    $("form-rule").addEventListener("submit", async (e) => {
      e.preventDefault();
      const grp = STATE.pendingRuleGroup;
      if (!grp) return;
      setInlineError("rule-error", "");
      try {
        await api("/api/smb/review/approve", {
          slug: STATE.activeSlug,
          bank_txn_ids: grp.bank_txn_ids,
          target_account_code: $("rule-account").value,
          create_rule: true,
          rule_scope: $("rule-scope").value,
          auto_approve_rule: $("rule-auto-approve").checked,
          rule_pattern: $("rule-pattern").value.trim(),
        });
        closeModal("modal-rule");
        showBanner("Approved " + grp.norm_payee + " and saved " + $("rule-scope").value + " rule.", "ok");
        await loadReviewTab();
      } catch (err) {
        setInlineError("rule-error", err.message);
      }
    });

    // Split modal events
    $("btn-add-split-row").addEventListener("click", () => {
      addSplitRow();
      updateSplitBalanceIndicator();
    });
    $("split-rows").addEventListener("input", updateSplitBalanceIndicator);
    $("split-rows").addEventListener("click", (e) => {
      const btn = e.target.closest("button[data-action='remove-split-row']");
      if (btn) {
        btn.closest(".split-line-row").remove();
        updateSplitBalanceIndicator();
      }
    });
    $("btn-save-split").addEventListener("click", async () => {
      const txn = STATE.pendingSplitTxn;
      if (!txn) return;
      setInlineError("split-error", "");
      try {
        const rows = Array.from(document.querySelectorAll("#split-rows .split-line-row"));
        const splits = rows.map((r) => ({
          account_code: r.querySelector(".split-acct").value,
          signed_cents: parseDollarsToCents(r.querySelector(".split-amt").value),
          memo: r.querySelector(".split-memo").value.trim(),
        }));
        await api("/api/smb/review/split", {
          slug: STATE.activeSlug,
          bank_txn_id: txn.bank_txn_id,
          splits,
        });
        closeModal("modal-split");
        showBanner("Saved split for bank txn #" + txn.bank_txn_id + ".", "ok");
        await loadReviewTab();
      } catch (err) {
        setInlineError("split-error", err.message);
      }
    });

    // Ask Client quick-question chips (populate editable box; never auto-submit)
    document.querySelectorAll(".ask-quick-chip").forEach((chip) => {
      chip.addEventListener("click", () => {
        const box = $("ask-question-text");
        if (!box) return;
        box.value = chip.dataset.q || "";
        box.focus();
      });
    });

    // Ask Client modal submit
    $("form-ask-client").addEventListener("submit", async (e) => {
      e.preventDefault();
      setInlineError("ask-error", "");
      try {
        await api("/api/smb/review/ask-client", {
          slug: STATE.activeSlug,
          bank_txn_ids: STATE.pendingAskTxnIds,
          question: $("ask-question-text").value.trim(),
        });
        closeModal("modal-ask-client");
        showBanner("Flagged " + STATE.pendingAskTxnIds.length + " transaction(s) for Ask Client.", "ok");
        await loadReviewTab();
      } catch (err) {
        setInlineError("ask-error", err.message);
      }
    });

    // Keyboard shortcuts on Review Queue
    document.addEventListener("keydown", (e) => {
      if (STATE.activeTab !== "review" || !STATE.activeSlug || anyModalOpen()) return;
      const tag = (document.activeElement && document.activeElement.tagName || "").toUpperCase();
      if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT") {
        if (e.key === "Escape") document.activeElement.blur();
        return;
      }
      const grp = getSelectedGroup();
      if (e.key === "/") {
        e.preventDefault();
        $("active-account-picker").focus();
      } else if (e.key === "ArrowDown") {
        e.preventDefault();
        if (STATE.selectedGroupIdx < STATE.visibleGroups.length - 1) {
          STATE.selectedGroupIdx += 1;
          renderReviewQueue();
        }
      } else if (e.key === "ArrowUp") {
        e.preventDefault();
        if (STATE.selectedGroupIdx > 0) {
          STATE.selectedGroupIdx -= 1;
          renderReviewQueue();
        }
      } else if (e.key === "Enter" && grp) {
        e.preventDefault();
        approveGroup(grp);
      } else if (e.key === "r" && grp) {
        e.preventDefault();
        openRuleModal(grp);
      } else if (e.key === "d" && grp) {
        e.preventDefault();
        markGroupDraw(grp);
      } else if (e.key === "x" && grp) {
        e.preventDefault();
        markTransferForTxns(grp.transactions || []);
      } else if (e.key === "s" && grp && grp.transactions && grp.transactions[0]) {
        e.preventDefault();
        openSplitModal(grp.transactions[0]);
      } else if (e.key === "q" && grp) {
        e.preventDefault();
        openAskModal(grp.bank_txn_ids, grp.norm_payee);
      }
    });

    // Reconcile tab
    $("recon-batch").addEventListener("change", (e) => {
      const opt = e.target.selectedOptions[0];
      if (!opt || !opt.value) return;
      if (opt.dataset.ba) $("recon-account").value = opt.dataset.ba;
      if (opt.dataset.start) $("recon-start").value = opt.dataset.start;
      if (opt.dataset.end) $("recon-end").value = opt.dataset.end;
      if (opt.dataset.open !== "") $("recon-opening").value = (Number(opt.dataset.open) / 100).toFixed(2);
      if (opt.dataset.close !== "") $("recon-closing").value = (Number(opt.dataset.close) / 100).toFixed(2);
    });
    $("btn-recon-compute").addEventListener("click", () => runReconcileAction(false));
    $("btn-recon-finalize").addEventListener("click", () => runReconcileAction(true));
    if ($("btn-recon-draft")) {
      $("btn-recon-draft").addEventListener("click", async () => {
        if (!STATE.activeSlug) return;
        try {
          const baId = parseInt($("recon-account").value, 10);
          const openCents = parseDollarsToCents($("recon-opening").value);
          const closeCents = parseDollarsToCents($("recon-closing").value);
          const actor = ($("recon-actor-name") ? $("recon-actor-name").value.trim() : "") || "cpa";
          await api("/api/smb/reconcile/draft", {
            slug: STATE.activeSlug,
            bank_account_id: baId,
            period_start: $("recon-start").value,
            period_end: $("recon-end").value,
            opening_cents: openCents,
            closing_cents: closeCents,
            prepared_by: actor,
            note: $("recon-note").value.trim(),
          });
          showBanner("Draft reconciliation saved by preparer '" + actor + "'.", "ok");
          await loadReconcileTab();
        } catch (err) {
          showBanner("Draft reconciliation failed: " + err.message, "err");
        }
      });
    }
    if ($("btn-recon-signoff")) {
      $("btn-recon-signoff").addEventListener("click", async () => {
        if (!STATE.activeSlug) return;
        try {
          const baId = parseInt($("recon-account").value, 10);
          const reviewer = ($("recon-actor-name") ? $("recon-actor-name").value.trim() : "");
          if (!reviewer) throw new Error("Enter a Reviewer name distinct from the preparer.");
          await api("/api/smb/reconcile/signoff", {
            slug: STATE.activeSlug,
            bank_account_id: baId,
            period_start: $("recon-start").value,
            period_end: $("recon-end").value,
            reviewer,
            note: $("recon-note").value.trim(),
          });
          showBanner("Reviewer '" + reviewer + "' signed off draft reconciliation.", "ok");
          await loadReconcileTab();
        } catch (err) {
          showBanner("Reconciliation sign-off failed: " + err.message, "err");
        }
      });
    }
    if ($("btn-toggle-signoff-policy")) {
      $("btn-toggle-signoff-policy").addEventListener("click", async () => {
        if (!STATE.activeSlug) return;
        try {
          const cur = await api("/api/smb/policy?slug=" + encodeURIComponent(STATE.activeSlug));
          const nextVal = !cur.require_two_step_signoff;
          const updated = await api("/api/smb/policy", {
            slug: STATE.activeSlug,
            require_two_step_signoff: nextVal,
            actor: ($("review-actor-name") ? $("review-actor-name").value.trim() : "") || "cpa",
          });
          const badge = $("signoff-policy-badge");
          if (badge) {
            badge.textContent = updated.require_two_step_signoff
              ? "Two-Step Sign-Off Required"
              : "Solo CPA Mode (Disabled)";
            badge.className = updated.require_two_step_signoff ? "badge-warn" : "badge-sec";
          }
          showBanner(
            updated.require_two_step_signoff
              ? "Enabled Two-Step Sign-Off (Preparer → Reviewer)."
              : "Disabled Two-Step Sign-Off (Solo CPA Mode).",
            "ok"
          );
        } catch (err) {
          showBanner("Policy update failed: " + err.message, "err");
        }
      });
    }
    if ($("btn-review-signoff-ready")) {
      $("btn-review-signoff-ready").addEventListener("click", async () => {
        if (!STATE.activeSlug) return;
        try {
          const reviewer = ($("review-actor-name") ? $("review-actor-name").value.trim() : "");
          if (!reviewer) throw new Error("Enter a Reviewer name in the Actor / Reviewer field first.");
          const q = await api("/api/smb/review-queue?slug=" + encodeURIComponent(STATE.activeSlug) + "&status=ready");
          const ids = [];
          (q.groups || []).forEach((g) => (g.bank_txn_ids || []).forEach((id) => ids.push(id)));
          if (!ids.length) throw new Error("No 'ready' transactions awaiting reviewer sign-off.");
          const res = await api("/api/smb/review/signoff", {
            slug: STATE.activeSlug,
            bank_txn_ids: ids,
            reviewer,
          });
          showBanner("Reviewer '" + reviewer + "' signed off " + res.signed_off_count + " ready transaction(s).", "ok");
          await loadReviewTab();
        } catch (err) {
          showBanner("Reviewer sign-off failed: " + err.message, "err");
        }
      });
    }
    $("btn-recon-refresh").addEventListener("click", loadReconcileTab);

    // Reports subtabs & GL drill-down
    $("report-subtabs").addEventListener("click", (e) => {
      const btn = e.target.closest("button[data-report]");
      if (!btn) return;
      STATE.activeReport = btn.dataset.report;
      document.querySelectorAll("#report-subtabs .subtab").forEach((b) => b.classList.toggle("active", b === btn));
      runActiveReport();
    });
    $("btn-run-report").addEventListener("click", runActiveReport);
    $("report-output-container").addEventListener("click", (e) => {
      const tr = e.target.closest("tr[data-drill-tax-line], tr[data-drill-acct]");
      if (!tr) return;
      openGlDrilldown({
        taxLine: tr.dataset.drillTaxLine || null,
        accountCode: tr.dataset.drillAcct || null,
      });
    });

    // Tax & 1099s tab
    $("tax-1099-year").addEventListener("change", () => { load1099Worksheet(); load1040Es(); });
    $("btn-refresh-1099").addEventListener("click", load1099Worksheet);
    $("btn-refresh-1040es").addEventListener("click", load1040Es);
    $("form-vendor").addEventListener("submit", async (e) => {
      e.preventDefault();
      if (!STATE.activeSlug) return;
      try {
        await api("/api/smb/vendors", {
          slug: STATE.activeSlug,
          name: $("v-name").value.trim(),
          tax_classification: $("v-class").value,
          w9_status: $("v-w9").value,
          tin_last4: $("v-tin").value.trim(),
          aliases: $("v-aliases").value.trim(),
          is_legal_or_medical: $("v-legal").checked,
        });
        $("form-vendor").reset();
        showBanner("Saved vendor record.", "ok");
        await loadTaxTab();
      } catch (err) {
        showBanner("Vendor save failed: " + err.message, "err");
      }
    });
    $("form-tax-profile").addEventListener("submit", async (e) => {
      e.preventDefault();
      if (!STATE.activeSlug) return;
      try {
        const ty = parseInt($("tax-1099-year").value || "2026", 10);
        await api("/api/smb/tax-profile", {
          slug: STATE.activeSlug,
          tax_year: ty,
          filing_status: $("tp-status").value,
          prior_year_tax_cents: parseDollarsToCents($("tp-prior-tax").value || "0") || 0,
          prior_year_agi_cents: parseDollarsToCents($("tp-prior-agi").value || "0") || 0,
          w2_wages_cents: parseDollarsToCents($("tp-w2").value || "0") || 0,
          is_sstb: $("tp-sstb").checked,
        });
        showBanner("Updated tax profile for TY" + ty + ".", "ok");
        await load1040Es();
      } catch (err) {
        showBanner("Tax profile update failed: " + err.message, "err");
      }
    });
    $("btn-build-packet").addEventListener("click", buildPacket);
    $("btn-download-packet").addEventListener("click", downloadPacket);
    const btnDlXlsx = $("btn-download-xlsx");
    if (btnDlXlsx) {
      btnDlXlsx.addEventListener("click", () => downloadWorkpapersXlsx($("packet-year") && $("packet-year").value));
    }
    const btnRepDlXlsx = $("btn-report-download-xlsx");
    if (btnRepDlXlsx) {
      btnRepDlXlsx.addEventListener("click", () => downloadWorkpapersXlsx($("report-year") && $("report-year").value));
    }
    $("btn-export-ask-md").addEventListener("click", async () => {
      if (!STATE.activeSlug) return;
      const d = await api("/api/smb/ask-client/export?slug=" + encodeURIComponent(STATE.activeSlug) + "&format=markdown");
      const pre = $("ask-export-out");
      pre.classList.remove("hidden");
      pre.textContent = d.content;
    });
    $("btn-export-ask-csv").addEventListener("click", async () => {
      if (!STATE.activeSlug) return;
      const d = await api("/api/smb/ask-client/export?slug=" + encodeURIComponent(STATE.activeSlug) + "&format=csv");
      const pre = $("ask-export-out");
      pre.classList.remove("hidden");
      pre.textContent = d.content;
    });
    const btnDlAskCsv = $("btn-download-ask-csv");
    if (btnDlAskCsv) {
      btnDlAskCsv.addEventListener("click", async () => {
        if (!STATE.activeSlug) return;
        try {
          const d = await api("/api/smb/ask-client/export?slug=" + encodeURIComponent(STATE.activeSlug) + "&format=csv");
          const blob = new Blob([String(d.content || "")], { type: "text/csv;charset=utf-8" });
          await saveBlobFile(blob, STATE.activeSlug + "_ask_client.csv");
        } catch (err) {
          showBanner("Ask-client CSV download failed: " + err.message, "err");
        }
      });
    }

    // Ask (Read-Only) chat
    $("chat-clear").addEventListener("click", () => {
      STATE.chatHistory = [];
      $("chat-out").innerHTML = "";
    });
    $("chat-send").addEventListener("click", async () => {
      const msg = $("chat-input").value.trim();
      if (!msg) return;
      const sendBtn = $("chat-send");
      const origBtnLabel = sendBtn.textContent;
      const modelName = $("llm-model").value.trim() || "qwen3:8b";
      const out = $("chat-out");

      sendBtn.disabled = true;
      sendBtn.textContent = "Working...";

      out.innerHTML =
        '<div class="agent-progress" id="chat-progress-card">' +
          '<div class="agent-progress-head">' +
            '<div class="agent-progress-left">' +
              '<span class="spinner-ring" id="chat-spinner"></span>' +
              '<span id="chat-status-label">Connecting to local model (' + esc(modelName) + ")...</span>" +
            "</div>" +
            '<span class="agent-timer" id="chat-timer">0.0s</span>' +
          "</div>" +
          '<ul class="agent-steps" id="chat-step-list"></ul>' +
        "</div>" +
        '<div id="chat-live-reply"></div>';

      const statusEl = $("chat-status-label");
      const timerEl = $("chat-timer");
      const stepsEl = $("chat-step-list");
      const liveReplyEl = $("chat-live-reply");
      const progressCard = $("chat-progress-card");

      const t0 = Date.now();
      const timerId = setInterval(() => {
        if (timerEl) {
          timerEl.textContent = ((Date.now() - t0) / 1000).toFixed(1) + "s";
        }
      }, 100);

      function addStep(text, isDone) {
        if (!stepsEl) return null;
        const li = document.createElement("li");
        const icon = document.createElement("span");
        icon.className = isDone ? "step-ok" : "step-run";
        icon.textContent = isDone ? "✓" : "●";
        const span = document.createElement("span");
        span.textContent = text;
        li.appendChild(icon);
        li.appendChild(span);
        stepsEl.appendChild(li);
        return { li, icon, span };
      }

      const reqBody = {
        base_url: $("llm-url").value.trim(),
        model: modelName,
        message: msg,
        history: STATE.chatHistory,
        allow_ledger_writes: $("chat-allow-writes").checked,
        allow_private_lan: $("chat-allow-lan").checked,
        no_think: $("chat-no-think") ? $("chat-no-think").checked : true,
        slug: STATE.activeSlug || null,
      };

      let pendingToolStep = null;
      let turnRaw = "";
      let activeScope = STATE.activeSlug ? "SMB" : "INSTITUTIONAL";
      let finalResult = null;

      function renderFinalResult(res) {
        STATE.chatHistory.push({ role: "user", content: msg }, { role: "assistant", content: res.reply });
        const totalSec = ((Date.now() - t0) / 1000).toFixed(1);
        if (progressCard) progressCard.classList.add("done");
        const spin = $("chat-spinner");
        if (spin) {
          spin.className = "step-ok";
          spin.textContent = "✓";
        }
        if (statusEl) {
          const toolCount = (res.tool_trace || []).length;
          statusEl.textContent =
            "Completed locally in " + totalSec + "s" +
            (toolCount ? " · " + toolCount + " deterministic tool call(s) verified" : "");
        }
        if (timerEl) timerEl.textContent = totalSec + "s";

        let html = '<div class="hit"><div class="hit-meta">Assistant Reply' +
          (res.tool_scope ? " · " + esc(res.tool_scope.toUpperCase()) + " Mode" : "") +
          "</div>" + renderMarkdownSafe(res.reply) + "</div>";
        if (res.tool_trace && res.tool_trace.length) {
          const toolNames = res.tool_trace.map((t) => t.tool).join(", ");
          html += '<details class="reasoning-box"><summary>Verified Tool Calls (' +
            esc(res.tool_trace.length) + ": " + esc(toolNames) + ')</summary><pre class="code-out">' +
            esc(JSON.stringify(res.tool_trace, null, 2)) + "</pre></details>";
        }
        if (res.reasoning_trace && res.reasoning_trace.length) {
          html += '<details class="reasoning-box"><summary>Model Reasoning Trace (' + esc(res.reasoning_trace.length) + ')</summary><pre class="code-out">' +
            esc(res.reasoning_trace.join("\n---\n")) + "</pre></details>";
        }
        if (liveReplyEl) liveReplyEl.innerHTML = html;
      }

      try {
        const resp = await fetch("/api/chat/stream", {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            "X-LocalCPA-Token": SESSION_TOKEN,
          },
          body: JSON.stringify(reqBody),
        });
        if (!resp.ok || !resp.body) {
          const errObj = await resp.json().catch(() => ({}));
          throw new Error(errObj.error || ("HTTP " + resp.status));
        }

        const reader = resp.body.getReader();
        const decoder = new TextDecoder();
        let buf = "";

        const handleEvent = (ev) => {
          if (!ev || !ev.event) return;
          if (ev.event === "start") {
            activeScope = String(ev.tool_scope || "smb").toUpperCase();
            addStep(
              "Connected to " + ev.model + " · " + ev.tool_count + " " +
              (ev.tool_scope === "smb" ? "read-only SMB" : "CPA") + " tools ready",
              true
            );
            if (statusEl) statusEl.textContent = "Routing question with " + ev.model + "...";
          } else if (ev.event === "llm_turn") {
            turnRaw = "";
            if (ev.turn > 1 && statusEl) {
              statusEl.textContent = "Drafting CPA summary with " + ev.model + "...";
            }
          } else if (ev.event === "thinking") {
            if (statusEl) {
              statusEl.textContent = "Model reasoning locally... (" + Number(ev.chars || 0).toLocaleString("en-US") + " chars)";
            }
          } else if (ev.event === "tool_start") {
            const argStr = ev.args && Object.keys(ev.args).length ? JSON.stringify(ev.args) : "{}";
            if (statusEl) statusEl.textContent = "Running deterministic tool " + ev.tool + "...";
            pendingToolStep = addStep("Running " + ev.tool + "(" + argStr + ")...", false);
          } else if (ev.event === "tool_done") {
            if (pendingToolStep) {
              pendingToolStep.icon.className = "step-ok";
              pendingToolStep.icon.textContent = "✓";
              pendingToolStep.span.textContent =
                "Verified " + ev.tool + " in " + ev.elapsed_ms + "ms";
              pendingToolStep = null;
            } else {
              addStep("Verified " + ev.tool + " in " + ev.elapsed_ms + "ms", true);
            }
            if (statusEl) statusEl.textContent = "Drafting CPA summary from verified tool output...";
          } else if (ev.event === "delta") {
            turnRaw += String(ev.text || "");
            let visible = turnRaw;
            const closeIdx = turnRaw.toLowerCase().indexOf("</think>");
            if (closeIdx !== -1) {
              visible = turnRaw.slice(closeIdx + 8).trimStart();
            } else if (turnRaw.trimStart().toLowerCase().startsWith("<think>")) {
              if (statusEl) {
                statusEl.textContent = "Model reasoning locally... (" + turnRaw.length.toLocaleString("en-US") + " chars)";
              }
              return;
            }
            if (visible && liveReplyEl) {
              if (statusEl) statusEl.textContent = "Streaming CPA reply...";
              liveReplyEl.innerHTML =
                '<div class="hit"><div class="hit-meta">Assistant Reply · ' +
                esc(activeScope) + " Mode · Streaming...</div>" +
                renderMarkdownSafe(visible) + "</div>";
            }
          } else if (ev.event === "done" && ev.result) {
            finalResult = ev.result;
            renderFinalResult(ev.result);
          } else if (ev.event === "error") {
            throw new Error(ev.error || "Local LLM stream failed");
          }
        };

        while (true) {
          const { value, done } = await reader.read();
          if (done) break;
          buf += decoder.decode(value, { stream: true });
          let nl = buf.indexOf("\n");
          while (nl !== -1) {
            const line = buf.slice(0, nl).trim();
            buf = buf.slice(nl + 1);
            if (line) {
              handleEvent(JSON.parse(line));
            }
            nl = buf.indexOf("\n");
          }
        }
        if (buf.trim()) {
          handleEvent(JSON.parse(buf.trim()));
        }
        if (!finalResult) {
          throw new Error("Stream ended before final reply arrived.");
        }
      } catch (err) {
        if (progressCard) progressCard.remove();
        out.innerHTML = '<span class="badge-err">' + esc(err.message) + "</span>";
      } finally {
        clearInterval(timerId);
        sendBtn.disabled = false;
        sendBtn.textContent = origBtnLabel;
      }
    });

    // Institutional / Advanced subtabs
    $("adv-subtabs").addEventListener("click", (e) => {
      const btn = e.target.closest("button[data-adv]");
      if (!btn) return;
      STATE.activeAdv = btn.dataset.adv;
      document.querySelectorAll("#adv-subtabs .subtab").forEach((b) => b.classList.toggle("active", b === btn));
      document.querySelectorAll(".adv-panel").forEach((p) => p.classList.toggle("active", p.id === "adv-" + STATE.activeAdv));
      if (STATE.activeAdv === "ledger") refreshAdvLedger();
      if (STATE.activeAdv === "rag") loadRagStats();
    });

    // Calculators
    $("calc-op").addEventListener("change", () => {
      const t = STATE.calcMeta[$("calc-op").value];
      if (!t) return;
      $("calc-desc").textContent = t.description;
      $("calc-json").value = JSON.stringify(t.example || {}, null, 2);
    });
    $("calc-run").addEventListener("click", async () => {
      const op = $("calc-op").value;
      const st = $("calc-status");
      const out = $("calc-out");
      try {
        const params = JSON.parse($("calc-json").value);
        const res = await api("/api/calc/run", { op, params });
        if (res.je_check) {
          st.innerHTML = res.je_check.balanced
            ? '<span class="badge-ok">JE BALANCED (Dr == Cr)</span>'
            : '<span class="badge-err">JE OUT OF BALANCE</span>';
        } else if (res.balanced !== undefined) {
          st.innerHTML = res.balanced
            ? '<span class="badge-ok">BALANCED</span>'
            : '<span class="badge-err">UNBALANCED</span>';
        } else {
          st.innerHTML = '<span class="badge-ok">EXACT DECIMAL RESULT</span>';
        }
        out.textContent = JSON.stringify(res, null, 2);
      } catch (err) {
        st.innerHTML = '<span class="badge-err">ERROR</span>';
        out.textContent = err.message;
      }
    });

    // Manual / GASB Ledger
    $("btn-ledger-init-gasb").addEventListener("click", () => ledgerInit("gasb-municipal"));
    $("btn-ledger-init-comm").addEventListener("click", () => ledgerInit("commercial"));
    $("btn-ledger-init-schedc").addEventListener("click", () => ledgerInit("schedule-c-cash"));
    $("btn-ledger-refresh").addEventListener("click", refreshAdvLedger);
    $("ledger-post-btn").addEventListener("click", async () => {
      try {
        const body = JSON.parse($("post-json").value);
        await api("/api/ledger/post", body);
        await refreshAdvLedger();
      } catch (err) {
        $("ledger-status").innerHTML = '<span class="badge-err">Post rejected: ' + esc(err.message) + "</span>";
      }
    });
    $("btn-export-beancount").addEventListener("click", () => exportAdvLedger("beancount"));
    $("btn-export-csv").addEventListener("click", () => exportAdvLedger("csv"));
    $("btn-export-md").addEventListener("click", () => exportAdvLedger("markdown"));

    // Hybrid RAG Search
    $("rag-btn").addEventListener("click", async () => {
      const query = $("rag-q").value.trim();
      const domain = $("rag-dom").value;
      if (!query) return;
      try {
        const res = await api("/api/rag/search", { query, domain, top_k: 6 });
        const box = $("rag-results");
        if (!res.hits || !res.hits.length) {
          box.innerHTML = '<p class="hint">No matching passages found.</p>';
          return;
        }
        box.innerHTML = res.hits.map((h) =>
          '<div class="hit"><div class="hit-meta">' + esc(h.title) + " (p." + esc(h.page) + ") · " + esc(h.domain) +
          (h.citations ? " · cites: " + esc(h.citations) : "") + "</div><div>" + esc(h.content.slice(0, 900)) + "</div></div>"
        ).join("");
      } catch (err) {
        $("rag-results").innerHTML = '<span class="badge-err">' + esc(err.message) + "</span>";
      }
    });

    bindAgentEvents();
  }

  /* ==========================================================================
     v0.6 Agent-First 2-Pane Controller (Warm Paper & Bold Ink)
     ========================================================================== */
  let AGENT_REPORT = "schedule-c";
  let AGENT_VIEW_MODE = "agent";

  function setViewMode(mode) {
    AGENT_VIEW_MODE = mode === "classic" ? "classic" : "agent";
    const isAgent = AGENT_VIEW_MODE === "agent";
    $("agent-shell").classList.toggle("hidden", !isAgent);
    $("classic-nav").classList.toggle("hidden", isAgent);
    $("classic-main").classList.toggle("hidden", isAgent);
    $("btn-toggle-view-mode").textContent = isAgent ? "Classic View" : "Agent View";
    if (isAgent && STATE.activeSlug) {
      refreshAgentWorkspace();
    }
  }

  function plainGuardrailTitle(g) {
    if (g.has_prior_month_drift) {
      return "Coding Drift — Previously Posted to " + (g.prior_posted_account_code || "Another Account");
    }
    const flags = g.guardrail_flags || [];
    const joined = flags.join(" ").toLowerCase();
    if (joined.includes("de_minimis")) return "Over $2,500 — Capitalize as Equipment or Expense?";
    if (joined.includes("1099_k") || joined.includes("net_processor")) return "Card Processor Payout — Check Merchant Fees";
    if (joined.includes("transfer") || joined.includes("card_payment")) return "Matched Account Transfer / Card Payment";
    if (joined.includes("owner_draw") || joined.includes("commingled")) return "Looks Like Personal Spend (Owner Draw)";
    if (joined.includes("split")) return "Mixed Payee — Review or Split Before Posting";
    return "Needs a Quick Category Check";
  }

  async function refreshAgentReport() {
    if (!STATE.activeSlug) return;
    const canvas = $("ag-report-canvas");
    if (!canvas) return;
    const ty = $("ag-report-year").value || "2026";
    $("report-year").value = ty;
    $("report-start").value = ty + "-01-01";
    $("report-end").value = ty + "-12-31";
    $("tax-1099-year").value = ty === "2025" ? "2025" : "2026";

    canvas.innerHTML = '<p class="hint">Updating exact integer-cent report...</p>';
    try {
      if (AGENT_REPORT === "1099") {
        await load1099Worksheet();
        canvas.innerHTML = $("tax-1099-output").innerHTML;
      } else {
        STATE.activeReport = AGENT_REPORT;
        await runActiveReport();
        canvas.innerHTML = $("report-output-container").innerHTML;
      }
    } catch (err) {
      canvas.innerHTML = '<div class="banner banner-err">' + esc(err.message) + "</div>";
    }
  }

  function renderAgentDecisions(qData) {
    const list = $("ag-decision-list");
    if (!list) return;
    const counts = (qData && qData.counts_by_status) || {};
    const needs = counts.needs_review || 0;
    const ready = counts.ready || 0;
    $("ag-needs-pill").textContent = needs + " left";
    $("ag-needs-pill").className = "paper-pill " + (needs === 0 ? "ok" : "warn");
    $("ag-ready-count").textContent = String(ready);
    $("ag-step-2-sub").textContent = needs === 0 ? "All reviewed" : needs + " items left";
    $("ag-step-2").className = "agent-step " + (needs === 0 ? "done" : "active");

    const groups = (qData && qData.groups) || [];
    if (!groups.length) {
      list.innerHTML = '<div class="banner banner-ok">All caught up! No transactions waiting for review.</div>';
      return;
    }

    const acctNameMap = {};
    ((STATE.workspaceDetail && STATE.workspaceDetail.accounts) || []).forEach((a) => {
      acctNameMap[a.code] = a.name;
    });

    list.innerHTML = groups.slice(0, 8).map((g, idx) => {
      const txns = g.transactions || [];
      const amtStr = fmtCents(g.net_cents);
      const title = plainGuardrailTitle(g);
      const flagsJoined = (g.guardrail_flags || []).join(" ").toLowerCase();
      let suggested = g.suggested_account_code || "";
      let primaryBtn = '<button type="button" class="btn-pop" data-ag-act="approve">Approve</button>';

      if (g.has_de_minimis_flag || flagsJoined.includes("de_minimis")) {
        if (!suggested && acctNameMap["1500"]) suggested = "1500";
        primaryBtn = '<button type="button" class="btn-pop" data-ag-act="approve">Recommended: Capitalize (' + esc(suggested || "1500") + ")</button>";
      } else if (g.paired_count > 0 || flagsJoined.includes("transfer") || flagsJoined.includes("card_payment")) {
        primaryBtn = '<button type="button" class="btn-pop" data-ag-act="transfer">Recommended: Mark Transfer</button>';
      } else if (flagsJoined.includes("owner_draw") || flagsJoined.includes("commingled")) {
        primaryBtn = '<button type="button" class="btn-pop" data-ag-act="draw">Recommended: Owner Draw</button>';
      } else if (suggested) {
        const shortName = acctNameMap[suggested] ? (" · " + acctNameMap[suggested]) : "";
        primaryBtn = '<button type="button" class="btn-pop" data-ag-act="approve">Approve ' + esc(suggested + shortName) + "</button>";
      }

      const note = g.reason || g.guardrail_reason || (txns.length + " transaction" + (txns.length === 1 ? "" : "s") + " grouped under this payee.");
      return (
        '<div class="decision-card" data-ag-idx="' + idx + '">' +
          '<div class="decision-top">' +
            '<span class="decision-payee">' + esc(g.norm_payee || "(Unnamed Payee)") + "</span>" +
            '<span class="decision-amt">' + esc(amtStr) + "</span>" +
          "</div>" +
          '<div><span class="paper-pill warn">' + esc(title) + "</span></div>" +
          '<div class="decision-reason">' + esc(note) + "</div>" +
          '<div class="decision-controls">' +
            '<select class="ag-acct-select" aria-label="Category">' + accountOptionsHtml(suggested) + "</select>" +
            primaryBtn +
            (flagsJoined.includes("owner_draw") ? "" : '<button type="button" class="btn-pop-sec" data-ag-act="draw">Owner Draw</button>') +
            (flagsJoined.includes("transfer") || flagsJoined.includes("card_payment") ? "" : '<button type="button" class="btn-pop-sec" data-ag-act="transfer">Transfer</button>') +
            '<button type="button" class="btn-pop-sec" data-ag-act="ask">Ask Client</button>' +
          "</div>" +
        "</div>"
      );
    }).join("");
  }

  async function refreshAgentWorkspace() {
    if (!STATE.activeSlug || !STATE.workspaceDetail) return;
    const d = STATE.workspaceDetail;
    const w = d.workspace || {};
    const c = d.counts || {};
    const bas = d.bank_accounts || [];

    // Populate agent bank account dropdown
    const sel = $("ag-bank-account");
    if (sel) {
      sel.innerHTML = bas.length
        ? bas.map((b) => '<option value="' + esc(b.id) + '">' + esc(b.account_code + " · " + (b.institution || b.account_name || b.kind) + (b.last4 ? " (••" + b.last4 + ")" : "")) + "</option>").join("")
        : '<option value="__auto_checking__">1010 · Operating Checking (auto-create)</option>';
    }

    const ty = String(w.tax_year || 2026);
    $("ag-report-year").value = ty === "2025" ? "2025" : "2026";
    $("ag-report-heading").textContent = (w.display_name || STATE.activeSlug) + " — Live Reports";

    // Update 4-step progress strip
    const firmRow = STATE.workspaces.find((x) => x.slug === STATE.activeSlug) || {};
    const batches = (d.batches || []).length;
    const needs = firmRow.needs_review_count || 0;
    const unrec = firmRow.unreconciled_batches_count || 0;
    const w9Miss = firmRow.missing_w9_1099_count || 0;

    $("ag-step-1").className = "agent-step " + (batches > 0 ? "done" : "active");
    $("ag-step-1-sub").textContent = batches > 0 ? batches + " statements tied out" : "Drop CSV or PDF";
    // Auto-show import card only for brand-new workspaces with 0 statements
    const impCard = $("agent-import-card");
    if (impCard && batches === 0) impCard.classList.remove("hidden");
    $("ag-step-2").className = "agent-step " + (needs === 0 && batches > 0 ? "done" : (needs > 0 ? "active" : ""));
    $("ag-step-2-sub").textContent = needs === 0 ? "All reviewed" : needs + " items left";
    $("ag-step-3").className = "agent-step " + (unrec === 0 && batches > 0 ? "done" : "");
    $("ag-step-3-sub").textContent = unrec === 0 ? "Reconciled" : unrec + " batches open";
    $("ag-step-4").className = "agent-step " + (needs === 0 && unrec === 0 && batches > 0 ? "done" : "");
    $("ag-step-4-sub").textContent = w9Miss > 0 ? w9Miss + " W-9 missing" : "Ready to export";
    $("ag-w9-pill").textContent = w9Miss > 0 ? w9Miss + " Missing W-9" : "W-9s Complete";
    $("ag-w9-pill").className = "paper-pill " + (w9Miss > 0 ? "warn" : "ok");

    // Fetch needs_review queue for plain-English decision cards
    try {
      const qData = await api("/api/smb/review-queue?slug=" + encodeURIComponent(STATE.activeSlug) + "&status=needs_review");
      STATE.queueData = qData;
      renderAgentDecisions(qData);
    } catch (_err) {
      // Non-fatal
    }
    await refreshAgentReport();
  }

  function applyTheme(theme) {
    const isDark = theme === "dark";
    document.body.classList.toggle("theme-dark", isDark);
    const tbtn = $("btn-toggle-theme");
    if (tbtn) tbtn.textContent = isDark ? "Light Mode" : "Dark Mode";
    try {
      localStorage.setItem("local_cpa_theme", isDark ? "dark" : "light");
    } catch (_e) {
      // Ignore storage errors
    }
  }

  function bindAgentEvents() {
    let savedTheme = "light";
    try {
      savedTheme = localStorage.getItem("local_cpa_theme") || "light";
    } catch (_e) {
      savedTheme = "light";
    }
    applyTheme(savedTheme);
    const themeBtn = $("btn-toggle-theme");
    if (themeBtn) {
      themeBtn.addEventListener("click", () => {
        applyTheme(document.body.classList.contains("theme-dark") ? "light" : "dark");
      });
    }

    const toggleBtn = $("btn-toggle-view-mode");
    if (toggleBtn) {
      toggleBtn.addEventListener("click", () => {
        setViewMode(AGENT_VIEW_MODE === "agent" ? "classic" : "agent");
      });
    }
    const newClientBtn = $("agent-btn-new-client");
    if (newClientBtn) {
      newClientBtn.addEventListener("click", () => openModal("modal-new-client"));
    }
    const toggleImpBtn = $("ag-btn-toggle-import");
    const closeImpBtn = $("ag-btn-close-import");
    const impCardEl = $("agent-import-card");
    if (toggleImpBtn && impCardEl) {
      toggleImpBtn.addEventListener("click", () => impCardEl.classList.toggle("hidden"));
    }
    if (closeImpBtn && impCardEl) {
      closeImpBtn.addEventListener("click", () => impCardEl.classList.add("hidden"));
    }

    // Dropzone click & file selection
    const dz = $("ag-dropzone");
    const fi = $("ag-file-input");
    if (dz && fi) {
      dz.addEventListener("click", () => fi.click());
      fi.addEventListener("change", () => {
        const f = fi.files && fi.files[0];
        $("ag-file-label").textContent = f ? "Selected: " + f.name : "Click or drop a Chase, BofA, Amex, Wells Fargo CSV or PDF";
      });
    }

    // Inline + Add Bank / Card sub-panel inside Guided View import card
    function suggestNextBankCode(kind) {
      const bankAccts = (STATE.workspaceDetail && STATE.workspaceDetail.bank_accounts) || [];
      const glAccts = (STATE.workspaceDetail && STATE.workspaceDetail.accounts) || [];
      const usedBankCodes = new Set(bankAccts.map((b) => String(b.account_code)));
      const acctTypeMap = {};
      glAccts.forEach((a) => { acctTypeMap[String(a.code)] = a.acct_type; });
      const expectedType = kind === "credit_card" ? "LIABILITY" : "ASSET";
      const isFree = (code) => !usedBankCodes.has(code) && (!acctTypeMap[code] || acctTypeMap[code] === expectedType);

      const candidates =
        kind === "credit_card"
          ? ["2110", "2120", "2130", "2140", "2150", "2160", "2170", "2180", "2190"]
          : kind === "savings"
            ? ["1020", "1025", "1030", "1035", "1040", "1015", "1010"]
            : ["1010", "1015", "1020", "1025", "1030", "1035", "1040", "1050"];

      for (const c of candidates) {
        if (isFree(c)) return c;
      }
      let num = kind === "credit_card" ? 2110 : 1010;
      const step = kind === "credit_card" ? 10 : 5;
      while (!isFree(String(num)) && num < 2999) {
        num += step;
      }
      return String(num);
    }

    function syncAgentAddAcctDefaults() {
      const kindEl = $("ag-ba-kind");
      const codeEl = $("ag-ba-code");
      const signEl = $("ag-ba-sign");
      if (!kindEl) return;
      const kind = kindEl.value || "checking";
      if (codeEl) codeEl.value = suggestNextBankCode(kind);
      if (signEl) signEl.value = kind === "credit_card" ? "positive_outflow" : "positive_inflow";
    }

    const btnToggleAddAcct = $("ag-btn-toggle-add-acct");
    const addAcctBox = $("ag-add-acct-box");
    const baKindEl = $("ag-ba-kind");
    const btnSaveAcct = $("ag-btn-save-acct");
    const btnCancelAcct = $("ag-btn-cancel-acct");

    if (btnToggleAddAcct && addAcctBox) {
      btnToggleAddAcct.addEventListener("click", () => {
        const opening = addAcctBox.classList.contains("hidden");
        addAcctBox.classList.toggle("hidden", !opening);
        setInlineError("ag-ba-error", "");
        if (opening) {
          syncAgentAddAcctDefaults();
        }
      });
    }
    if (baKindEl) {
      baKindEl.addEventListener("change", syncAgentAddAcctDefaults);
    }
    if (btnCancelAcct && addAcctBox) {
      btnCancelAcct.addEventListener("click", () => {
        addAcctBox.classList.add("hidden");
        setInlineError("ag-ba-error", "");
      });
    }
    if (addAcctBox && btnSaveAcct) {
      addAcctBox.addEventListener("keydown", (e) => {
        if (e.key === "Enter") {
          e.preventDefault();
          btnSaveAcct.click();
        }
      });
    }
    if (btnSaveAcct && addAcctBox) {
      btnSaveAcct.addEventListener("click", async () => {
        if (!STATE.activeSlug) return;
        setInlineError("ag-ba-error", "");
        const code = ($("ag-ba-code") ? $("ag-ba-code").value : "").trim();
        if (!code) {
          setInlineError("ag-ba-error", "GL Account Code is required (e.g. 1015 or 2110).");
          return;
        }
        const kind = $("ag-ba-kind") ? $("ag-ba-kind").value : "checking";
        const inst = ($("ag-ba-inst") ? $("ag-ba-inst").value : "").trim();
        const last4 = ($("ag-ba-last4") ? $("ag-ba-last4").value : "").trim();
        const sign = $("ag-ba-sign") ? $("ag-ba-sign").value : "positive_inflow";
        btnSaveAcct.disabled = true;
        try {
          const created = await api("/api/smb/bank-accounts", {
            slug: STATE.activeSlug,
            account_code: code,
            institution: inst,
            last4,
            kind,
            sign_convention: sign,
            opening_balance_cents: 0,
          });
          addAcctBox.classList.add("hidden");
          if ($("ag-ba-inst")) $("ag-ba-inst").value = "";
          if ($("ag-ba-last4")) $("ag-ba-last4").value = "";
          await selectWorkspace(STATE.activeSlug);
          const baSel = $("ag-bank-account");
          if (baSel && created && created.id != null) {
            baSel.value = String(created.id);
          }
          showBanner("Added bank/card account " + code + ".", "ok");
        } catch (err) {
          setInlineError("ag-ba-error", err.message);
        } finally {
          btnSaveAcct.disabled = false;
        }
      });
    }

    // Agent CSV/PDF import submit
    const impForm = $("agent-import-form");
    if (impForm) {
      impForm.addEventListener("submit", async (e) => {
        e.preventDefault();
        if (!STATE.activeSlug) return;
        const f = fi && fi.files && fi.files[0];
        const resBox = $("ag-import-result");
        if (!f) {
          resBox.className = "mt-10 banner banner-err";
          resBox.textContent = "Please choose a CSV or digital PDF statement file first.";
          return;
        }
        let baId = $("ag-bank-account").value;
        const opening = $("ag-opening").value.trim();
        const closing = $("ag-closing").value.trim();
        const isPdf = f.name.toLowerCase().endsWith(".pdf");

        resBox.className = "mt-10 banner banner-info";
        resBox.textContent = "Importing and verifying exact integer-cent tie-out...";
        try {
          if (baId === "__auto_checking__") {
            const createdAcct = await api("/api/smb/bank-accounts", {
              slug: STATE.activeSlug,
              account_code: "1010",
              account_name: "Operating Checking",
              kind: "checking",
              sign_convention: "positive_inflow",
              opening_balance_cents: 0,
            });
            baId = String(createdAcct.id);
          }
          const qs = new URLSearchParams({ slug: STATE.activeSlug, bank_account_id: baId, filename: f.name });
          const oCents = opening ? parseDollarsToCents(opening) : null;
          const cCents = closing ? parseDollarsToCents(closing) : null;
          if (oCents != null) qs.set("opening_cents", String(oCents));
          if (cCents != null) qs.set("closing_cents", String(cCents));

          const buf = await f.arrayBuffer();
          const resp = await fetch((isPdf ? "/api/smb/import-pdf?" : "/api/smb/import-csv?") + qs.toString(), {
            method: "POST",
            headers: {
              "X-LocalCPA-Token": SESSION_TOKEN,
              "Content-Type": isPdf ? "application/pdf" : "text/csv",
            },
            body: buf,
          });
          const data = await resp.json();
          if (!resp.ok) throw new Error(data.error || ("HTTP " + resp.status));
          const tied = data.reconciled_tie_out ? "$0.00 TIED" : ("Variance: " + fmtCents(data.variance_cents));
          resBox.className = "mt-10 banner " + (data.reconciled_tie_out ? "banner-ok" : "banner-warn");
          resBox.textContent = "Imported " + data.rows_inserted + " transactions · Tie-Out: " + tied + " · Continuity: " + (data.continuity_status || "ok");
          await selectWorkspace(STATE.activeSlug);
        } catch (err) {
          resBox.className = "mt-10 banner banner-err";
          resBox.textContent = err.message;
        }
      });
    }

    // Decision card 1-click actions
    const decList = $("ag-decision-list");
    if (decList) {
      decList.addEventListener("click", async (e) => {
        const btn = e.target.closest("button[data-ag-act]");
        if (!btn) return;
        const card = btn.closest(".decision-card");
        const idx = Number(card && card.dataset.agIdx);
        const groups = (STATE.queueData && STATE.queueData.groups) || [];
        const g = groups[idx];
        if (!g) return;
        const act = btn.dataset.agAct;
        const sel = card.querySelector(".ag-acct-select");
        const chosenAcct = sel ? sel.value : "";
        const tids = (g.transactions || []).map((t) => t.bank_txn_id);
        const banner = $("ag-decision-banner");
        try {
          if (act === "approve") {
            if (!chosenAcct) {
              banner.className = "banner banner-err mb-10";
              banner.textContent = "Pick a category from the dropdown first.";
              return;
            }
            await api("/api/smb/review/approve", {
              slug: STATE.activeSlug,
              bank_txn_ids: tids,
              target_account_code: chosenAcct,
              actor: currentReviewActor(),
            });
            banner.className = "banner banner-ok mb-10";
            banner.textContent = "Approved " + g.norm_payee + " (" + tids.length + " txn) — ready to post.";
          } else if (act === "draw") {
            await api("/api/smb/review/owner-draw", {
              slug: STATE.activeSlug,
              bank_txn_ids: tids,
              actor: currentReviewActor(),
            });
            banner.className = "banner banner-ok mb-10";
            banner.textContent = "Marked " + g.norm_payee + " as Owner Draw (0% tax impact).";
          } else if (act === "transfer") {
            for (const t of (g.transactions || [])) {
              if (t.status === "posted") continue;
              await api("/api/smb/review/transfer", {
                slug: STATE.activeSlug,
                bank_txn_id: t.bank_txn_id,
                paired_bank_txn_id: t.paired_bank_txn_id || null,
                actor: currentReviewActor(),
              });
            }
            banner.className = "banner banner-ok mb-10";
            banner.textContent = "Marked " + g.norm_payee + " as Account Transfer.";
          } else if (act === "ask") {
            openAskModal(tids, g.norm_payee);
            return;
          }
          await selectWorkspace(STATE.activeSlug);
        } catch (err) {
          banner.className = "banner banner-err mb-10";
          banner.textContent = err.message;
        }
      });
    }

    // Run Local AI Classifier button in Agent pane
    const aiClsBtn = $("ag-btn-ai-classify");
    if (aiClsBtn) {
      aiClsBtn.addEventListener("click", async () => {
        if (!STATE.activeSlug) return;
        const banner = $("ag-decision-banner");
        const orig = aiClsBtn.textContent;
        aiClsBtn.disabled = true;
        aiClsBtn.textContent = "Classifying...";
        banner.className = "banner banner-info mb-10";
        banner.textContent = "Running local AI classifier on uncovered payees (127.0.0.1)...";
        try {
          const res = await api("/api/smb/classify", {
            slug: STATE.activeSlug,
            base_url: ($("classify-llm-url").value || $("llm-url").value).trim(),
            model: ($("classify-llm-model").value || $("llm-model").value).trim(),
            allow_private_lan: $("classify-allow-lan").checked,
          });
          banner.className = "banner banner-ok mb-10";
          banner.textContent = "Local AI suggested categories for " + (res.groups_processed || 0) + " payee group(s) (" + (res.rows_updated || 0) + " rows) — review and approve below.";
          await selectWorkspace(STATE.activeSlug);
        } catch (err) {
          banner.className = "banner banner-err mb-10";
          banner.textContent = "Local AI classifier error: " + err.message;
        } finally {
          aiClsBtn.disabled = false;
          aiClsBtn.textContent = orig;
        }
      });
    }

    // Post Ready Entries button in Agent pane
    const postBtn = $("ag-btn-post-ready");
    if (postBtn) {
      postBtn.addEventListener("click", async () => {
        if (!STATE.activeSlug) return;
        const banner = $("ag-decision-banner");
        try {
          const res = await api("/api/smb/post-ready", { slug: STATE.activeSlug });
          banner.className = "banner banner-ok mb-10";
          banner.textContent = "Posted " + res.posted_entries + " hash-chained journal entries (" + res.posted_txns + " bank lines) to the ledger.";
          await selectWorkspace(STATE.activeSlug);
        } catch (err) {
          banner.className = "banner banner-err mb-10";
          banner.textContent = err.message;
        }
      });
    }

    // Build & Download Year-End Binder in Agent pane
    const buildBtn = $("ag-btn-build-packet");
    const dlBtn = $("ag-btn-download-packet");
    if (buildBtn) {
      buildBtn.addEventListener("click", async () => {
        if (!STATE.activeSlug) return;
        const ty = Number($("ag-report-year").value || "2026");
        const box = $("ag-packet-result");
        box.className = "mt-10 banner banner-info";
        box.textContent = "Building deterministic SHA-256 year-end binder...";
        try {
          const res = await api("/api/smb/packet", { slug: STATE.activeSlug, tax_year: ty });
          $("packet-year").value = String(ty);
          box.className = "mt-10 banner banner-ok";
          box.textContent = "Built " + res.file_count + " workpapers (" + res.byte_size + " bytes) · SHA-256: " + String(res.packet_sha256 || "").slice(0, 16);
          if (dlBtn) dlBtn.classList.remove("hidden");
        } catch (err) {
          box.className = "mt-10 banner banner-err";
          box.textContent = err.message;
        }
      });
    }
    if (dlBtn) {
      dlBtn.addEventListener("click", () => downloadPacket());
    }
    const agXlsxBtn = $("ag-btn-download-xlsx");
    if (agXlsxBtn) {
      agXlsxBtn.addEventListener("click", () => downloadWorkpapersXlsx($("ag-report-year") && $("ag-report-year").value));
    }

    // Right-Pane Live Report Tabs
    const rTabs = $("ag-report-tabs");
    if (rTabs) {
      rTabs.addEventListener("click", async (e) => {
        const btn = e.target.closest("button[data-ag-report]");
        if (!btn) return;
        AGENT_REPORT = btn.dataset.agReport;
        rTabs.querySelectorAll("button[data-ag-report]").forEach((b) => b.classList.toggle("active", b === btn));
        await refreshAgentReport();
      });
    }
    if ($("ag-report-year")) {
      $("ag-report-year").addEventListener("change", refreshAgentReport);
    }
    if ($("ag-btn-refresh-report")) {
      $("ag-btn-refresh-report").addEventListener("click", refreshAgentReport);
    }
    const collapseRepBtn = $("ag-btn-collapse-reports");
    const expandRepBtn = $("ag-btn-expand-reports");
    const agGridEl = $("agent-grid");
    if (collapseRepBtn && expandRepBtn && agGridEl) {
      collapseRepBtn.addEventListener("click", () => {
        agGridEl.classList.add("reports-collapsed");
        expandRepBtn.classList.remove("hidden");
      });
      expandRepBtn.addEventListener("click", () => {
        agGridEl.classList.remove("reports-collapsed");
        expandRepBtn.classList.add("hidden");
      });
    }
    // Drill-down clicks inside Right-Pane report canvas
    const rCanvas = $("ag-report-canvas");
    if (rCanvas) {
      rCanvas.addEventListener("click", (e) => {
        const row = e.target.closest("tr[data-drill-acct], tr[data-drill-tax-line]");
        if (!row) return;
        openGlDrilldown({
          accountCode: row.dataset.drillAcct || null,
          taxLine: row.dataset.drillTaxLine || null,
          title: row.dataset.drillTitle || "General Ledger Drill-Down",
        });
      });
    }

    // Mini Read-Only Local AI Ask box in Left Feed
    const askForm = $("agent-ask-form");
    const askOut = $("ag-ask-output");
    async function runAgentAsk(question) {
      if (!question || !STATE.activeSlug) return;
      askOut.classList.remove("hidden");
      askOut.innerHTML = '<p class="hint">Asking local assistant on 127.0.0.1...</p>';
      try {
        const res = await api("/api/chat", {
          slug: STATE.activeSlug,
          message: question,
          base_url: $("llm-url").value.trim(),
          model: $("llm-model").value.trim(),
        });
        askOut.innerHTML = renderMarkdownSafe(res.reply || "(No response)");
      } catch (err) {
        askOut.innerHTML = '<div class="banner banner-warn">Offline AI is turned off — open Setup &amp; Connections to enable Q&amp;A (' + esc(err.message) + ")</div>";
      }
    }
    if (askForm) {
      askForm.addEventListener("submit", async (e) => {
        e.preventDefault();
        const q = $("ag-ask-input").value.trim();
        if (!q) return;
        await runAgentAsk(q);
      });
    }
    document.querySelectorAll(".ag-chip").forEach((chip) => {
      chip.addEventListener("click", async () => {
        const q = chip.dataset.q || "";
        $("ag-ask-input").value = q;
        await runAgentAsk(q);
      });
    });

    // Setup & Connections Modal (Guided Mode Choice: Truly Local Scanned Bundle vs Claude/Grok)
    function switchSetupModeTab(mode) {
      const isCloud = mode === "cloud";
      const tabLocal = $("tab-btn-mode-local");
      const tabCloud = $("tab-btn-mode-cloud");
      const paneLocal = $("setup-pane-local");
      const paneCloud = $("setup-pane-cloud");
      if (tabLocal) {
        tabLocal.classList.toggle("active", !isCloud);
        tabLocal.setAttribute("aria-selected", String(!isCloud));
      }
      if (tabCloud) {
        tabCloud.classList.toggle("active", isCloud);
        tabCloud.setAttribute("aria-selected", String(isCloud));
      }
      if (paneLocal) paneLocal.classList.toggle("hidden", isCloud);
      if (paneCloud) paneCloud.classList.toggle("hidden", !isCloud);
    }
    async function openSetupModal(mode) {
      const m = $("modal-setup");
      if (m) m.classList.remove("hidden");
      switchSetupModeTab(mode === "cloud" ? "cloud" : "local");
      const aiCard = $("setup-offline-ai-card");
      if (aiCard) {
        aiCard.classList.toggle("setup-card-highlight", mode === true || mode === "local");
      }
      await loadSetupDoctor();
    }
    const btnOpenSetup = $("btn-open-setup");
    if (btnOpenSetup) {
      btnOpenSetup.addEventListener("click", () => openSetupModal("local"));
    }
    document.querySelectorAll("[data-open-offline-ai]").forEach((btn) => {
      btn.addEventListener("click", () => openSetupModal("local"));
    });
    document.querySelectorAll("[data-open-cloud-ai]").forEach((btn) => {
      btn.addEventListener("click", () => openSetupModal("cloud"));
    });
    document.querySelectorAll("[data-setup-mode]").forEach((tab) => {
      tab.addEventListener("click", () => switchSetupModeTab(tab.getAttribute("data-setup-mode") || "local"));
    });
    ["setup-bundle-include-llm", "setup-bundle-include-voice", "setup-local-ai-model-select", "setup-voice-model-select"].forEach((id) => {
      const el = $(id);
      if (el) el.addEventListener("change", () => _refreshSuggestedBundleCta());
    });
    const btnCopyGrok = $("btn-setup-copy-grok");
    if (btnCopyGrok) {
      btnCopyGrok.addEventListener("click", async () => {
        const cmd = STATE.lastMcpCommandLine || "localcpa setup --client grok --acknowledge-cloud-egress";
        const ok = await copyTextToClipboard(cmd);
        showSetupResult(
          ok ? "ok" : "info",
          (ok ? "Copied MCP command: " : "Run or add to Grok / Codex MCP config: ") + cmd
        );
      });
    }
    const btnDismissAiCallout = $("ag-callout-btn-dismiss");
    if (btnDismissAiCallout) {
      btnDismissAiCallout.addEventListener("click", () => {
        STATE.aiCalloutDismissed = true;
        const bar = $("agent-ai-callout");
        if (bar) bar.classList.add("hidden");
      });
    }
    const btnSetupRefresh = $("btn-setup-refresh");
    if (btnSetupRefresh) {
      btnSetupRefresh.addEventListener("click", () => loadSetupDoctor());
    }
    const btnSetupClaude = $("btn-setup-connect-claude");
    if (btnSetupClaude) {
      btnSetupClaude.addEventListener("click", () => runSetupAction("/api/setup/claude"));
    }
    const btnSetupSandbox = $("btn-setup-claude-sandbox");
    if (btnSetupSandbox) {
      btnSetupSandbox.addEventListener("click", () => runSetupAction("/api/setup/claude-code"));
    }
    const btnLocalAiEnable = $("btn-setup-local-ai-enable");
    if (btnLocalAiEnable) {
      btnLocalAiEnable.addEventListener("click", () => enableLocalAi());
    }
    const btnLocalAiCancel = $("btn-setup-local-ai-cancel");
    if (btnLocalAiCancel) {
      btnLocalAiCancel.addEventListener("click", () => cancelLocalAiDownload());
    }
    const btnLocalAiStop = $("btn-setup-local-ai-stop");
    if (btnLocalAiStop) {
      btnLocalAiStop.addEventListener("click", () => stopLocalAi());
    }
    const btnVoiceInstall = $("btn-setup-voice-install");
    if (btnVoiceInstall) {
      btnVoiceInstall.addEventListener("click", () => installLocalVoice());
    }
    const btnVoiceCancel = $("btn-setup-voice-cancel");
    if (btnVoiceCancel) {
      btnVoiceCancel.addEventListener("click", () => cancelLocalVoiceDownload());
    }
    const btnVoiceRemove = $("btn-setup-voice-remove");
    if (btnVoiceRemove) {
      btnVoiceRemove.addEventListener("click", () => removeLocalVoice());
    }
    bindVoiceDraftControls();
    const btnCopyDiag = $("btn-setup-copy-diag");
    if (btnCopyDiag) {
      btnCopyDiag.addEventListener("click", async () => {
        const txt = STATE.lastSupportReport || "";
        if (!txt) return;
        if (await copyTextToClipboard(txt)) {
          showSetupResult("ok", "Copied redacted support diagnostics to clipboard (no client names or username included).");
        } else {
          showSetupResult("info", txt);
        }
      });
    }
    const btnCopyPrompt = $("btn-setup-copy-prompt");
    if (btnCopyPrompt) {
      btnCopyPrompt.addEventListener("click", async () => {
        const el = $("setup-check-prompt");
        if (!el) return;
        if (await copyTextToClipboard(el.textContent || "")) {
          showSetupResult("ok", "Copied 10-second Local Check prompt. Paste it into Claude Desktop.");
        } else {
          showSetupResult("info", "Select and copy the prompt box below.");
        }
      });
    }
    document.querySelectorAll("[data-copy-ollama]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const cmd = btn.getAttribute("data-copy-ollama") || "";
        if (!cmd) return;
        const outEl = $("setup-ollama-result");
        const copied = await copyTextToClipboard(cmd);
        if (outEl) {
          outEl.className = "mt-10 banner " + (copied ? "banner-ok" : "banner-info");
          outEl.textContent = copied
            ? "Copied: " + cmd + " — paste into Terminal (Mac) or PowerShell (Windows), then click Re-Check above."
            : "Run in Terminal (Mac) or PowerShell (Windows): " + cmd;
          outEl.classList.remove("hidden");
        }
      });
    });
    const btnStop = $("btn-stop-server");
    if (btnStop) {
      btnStop.addEventListener("click", async () => {
        const nativeApi = window.pywebview && window.pywebview.api;
        if (nativeApi && typeof nativeApi.quit_app === "function") {
          try {
            const qres = await nativeApi.quit_app(SESSION_TOKEN);
            if (!qres || qres.ok !== false) {
              return;
            }
          } catch (_err) {
            // Fall through to HTTP shutdown if native bridge call failed
          }
        }
        try {
          await api("/api/shutdown", {});
        } catch (_err) {
          // Server may close the loopback socket right after queuing shutdown
        }
        document.body.innerHTML =
          '<div class="agent-empty">' +
          "<h2>LocalCPA Stopped</h2>" +
          "<p>Your local server on 127.0.0.1 has shut down cleanly. You can close this browser tab.</p>" +
          "</div>";
      });
    }
  }

  function showSetupResult(kind, msg) {
    const el = $("setup-action-result");
    if (!el) return;
    const cls =
      kind === "err" ? "banner-err"
      : kind === "warn" ? "banner-warn"
      : kind === "info" ? "banner-info"
      : "banner-ok";
    el.className = "mt-10 banner " + cls;
    el.textContent = msg;
    el.classList.remove("hidden");
  }

  async function loadSetupDoctor() {
    const sumEl = $("setup-doctor-summary");
    const claudeEl = $("setup-claude-status");
    if (!sumEl) return;
    sumEl.innerHTML = '<p class="hint">Checking local vault, PDF support, offline AI, and Claude Desktop...</p>';
    try {
      const doc = await api("/api/doctor");
      STATE.lastSupportReport = doc.redacted_support_report || "";
      if (doc.mcp_command && doc.mcp_command.command) {
        const mc = doc.mcp_command;
        STATE.lastMcpCommandLine = '"' + mc.command + '" ' + (mc.args || []).join(" ");
      }
      const syncHtml = doc.cloud_sync_warning
        ? '<div class="banner banner-err mt-10">' + esc(doc.cloud_sync_warning) + "</div>"
        : '<div class="banner banner-ok mt-10">Local Vault Safe: <code>' + esc(doc.data_dir) + "</code> (not inside OneDrive/Dropbox/iCloud)</div>";
      const pdfBadge = doc.pdf_intake_installed
        ? "Ready (built in)"
        : "CSV ready · bank PDF statements need the optional PDF add-on";
      const llmCount = (doc.local_llms || []).length;
      const llmBadge = llmCount > 0
        ? "Online (" + esc(doc.local_llms.map((x) => x.name).join(", ")) + ")"
        : "Not installed (optional — everything works without AI)";
      sumEl.innerHTML =
        "<p><strong>Version:</strong> v" + esc(doc.version) + " · <strong>Bank PDF Statements:</strong> " + esc(pdfBadge) + " · <strong>Offline Local AI:</strong> " + llmBadge + "</p>" +
        syncHtml +
        (doc.app_location_warning ? '<div class="banner banner-warn mt-10">' + esc(doc.app_location_warning) + "</div>" : "") +
        (doc.windows_ntfs_notice ? '<p class="hint mt-10">' + esc(doc.windows_ntfs_notice) + "</p>" : "");

      const cd = doc.claude_desktop || {};
      if (claudeEl) {
        const msixTag = cd.msix_detected ? " [Windows Store / MSIX detected]" : "";
        const conflictNote = cd.conflict_detected
          ? " NOTE: Both Windows Store (MSIX) and legacy Roaming Claude folders exist; wiring the active MSIX config."
          : "";
        const statusTxt = cd.has_local_cpa_entry
          ? "Claude Desktop detected" + msixTag + " & LocalCPA connector is already configured at: " + cd.active_config_path
          : cd.installed
            ? "Claude Desktop detected" + msixTag + " (config: " + cd.active_config_path + "). Click below to wire all 73 LocalCPA tools automatically."
            : "Claude Desktop app not detected on this PC yet. Download it from claude.ai/download — or skip Claude and work 100% offline right here.";
        claudeEl.textContent = statusTxt + conflictNote + (cd.stale_command_warning ? " WARNING: " + cd.stale_command_warning : "");
      }
      const btnStop = $("btn-stop-server");
      if (btnStop && doc.allow_shutdown) {
        btnStop.classList.remove("hidden");
      }
      await loadLocalAiStatus();
    } catch (err) {
      sumEl.innerHTML = '<div class="banner banner-err">Diagnostics failed: ' + esc(err.message) + "</div>";
    }
  }

  let _localAiPollTimer = null;

  function _showLocalAiStatus(kind, msg) {
    const el = $("setup-local-ai-status");
    if (!el) return;
    const cls =
      kind === "err" ? "banner-err"
      : kind === "warn" ? "banner-warn"
      : kind === "info" ? "banner-info"
      : "banner-ok";
    el.className = "mt-10 banner " + cls;
    el.textContent = msg;
    el.classList.remove("hidden");
  }

  function _showVoiceSetupStatus(kind, msg) {
    const el = $("setup-voice-status");
    if (!el) return;
    const cls =
      kind === "err" ? "banner-err"
      : kind === "warn" ? "banner-warn"
      : kind === "info" ? "banner-info"
      : "banner-ok";
    el.className = "mt-10 banner " + cls;
    el.textContent = msg;
    el.classList.remove("hidden");
  }

  function _syncVoiceBarsVisibility(isReady) {
    const prev = Boolean(STATE.voiceReady);
    STATE.voiceReady = Boolean(isReady);
    document.querySelectorAll("[data-voice-bar]").forEach((bar) => {
      bar.classList.toggle("hidden", !STATE.voiceReady);
    });
    if (prev !== STATE.voiceReady) {
      applyLocalAiAvailability(Boolean(STATE.llmReady));
    }
  }

  function _renderVoiceSetupState(vst) {
    if (!vst) return;
    _syncVoiceBarsVisibility(Boolean(vst.ready));
    const badge = $("setup-voice-badge");
    const details = $("setup-voice-details");
    const btnInst = $("btn-setup-voice-install");
    const btnCanc = $("btn-setup-voice-cancel");
    const btnRem = $("btn-setup-voice-remove");
    const progWrap = $("setup-voice-progress-wrap");
    const progEl = $("setup-voice-progress");
    const selEl = $("setup-voice-model-select");

    if (badge) {
      if (vst.ready) {
        badge.textContent = "Ready · Offline";
        badge.className = "badge-ok";
      } else if (vst.state === "downloading") {
        badge.textContent = "Downloading (" + Math.round(Number(vst.percent || 0)) + "%)";
        badge.className = "badge-warn";
      } else {
        badge.textContent = "~" + Math.round(Number(vst.total_download_mb || 322)) + " MB";
        badge.className = "badge-info";
      }
    }
    if (selEl && vst.active_voice_id && vst.state !== "downloading") {
      selEl.value = vst.active_voice_id;
    }
    if (btnInst) {
      btnInst.disabled = vst.state === "downloading";
      btnInst.textContent = vst.ready ? "Offline Voice Notes Ready" : "Install Offline Voice Notes";
    }
    if (btnCanc) {
      btnCanc.classList.toggle("hidden", vst.state !== "downloading");
    }
    if (btnRem) {
      const hasFiles = Boolean(vst.ready || (vst.installed_models && vst.installed_models.length > 0) || vst.engine_installed);
      btnRem.classList.toggle("hidden", !hasFiles || vst.state === "downloading");
    }
    if (progWrap && progEl) {
      const active = vst.state === "downloading";
      progWrap.classList.toggle("hidden", !active);
      progEl.value = Math.max(0, Math.min(100, Number(vst.percent || 0)));
    }
    if (vst.message) {
      const kind = vst.state === "error" ? "err" : vst.ready ? "ok" : "info";
      _showVoiceSetupStatus(kind, vst.message);
    }
  }

  let _lastLocalAiSnapshot = null;
  let _bundleDefaultsInitialized = false;
  let _pendingChainedVoiceInstall = null;

  function _describeScannedMachine(hw) {
    if (!hw) return "Local computer detected";
    let osLabel = "Computer";
    if (hw.os_name === "darwin") {
      osLabel = hw.is_apple_silicon ? "Apple Mac (Apple Silicon)" : "Intel Mac";
    } else if (hw.os_name === "windows") {
      osLabel = hw.arch === "arm64" ? "Windows 11 ARM PC" : "Windows PC";
    } else if (hw.os_name === "linux") {
      osLabel = "Linux Workstation";
    }
    const gpuPart = hw.nvidia_gpu_name
      ? " · " + hw.nvidia_gpu_name + " (" + hw.nvidia_vram_gb + " GB VRAM)"
      : "";
    return osLabel + gpuPart + " · " + hw.total_ram_gb + " GB Memory · " + hw.free_disk_gb + " GB Free Disk";
  }

  function _refreshSuggestedBundleCta() {
    const st = _lastLocalAiSnapshot;
    if (!st) return;
    const btnEnable = $("btn-setup-local-ai-enable");
    const chkLlm = $("setup-bundle-include-llm");
    const chkVoice = $("setup-bundle-include-voice");
    const modelSel = $("setup-local-ai-model-select");
    const voiceSel = $("setup-voice-model-select");
    if (!btnEnable) return;

    const llmBusy = st.state === "downloading" || st.state === "starting";
    const voiceBusy = Boolean(st.voice && st.voice.state === "downloading");
    if (llmBusy || voiceBusy) {
      btnEnable.disabled = true;
      if (st.state === "starting") {
        btnEnable.textContent = "Starting Offline AI...";
      } else if (llmBusy) {
        btnEnable.textContent = "Downloading Bundle... (" + Math.round(Number(st.percent || 0)) + "%)";
      } else {
        btnEnable.textContent = "Downloading Voice Notes... (" + Math.round(Number((st.voice && st.voice.percent) || 0)) + "%)";
      }
      return;
    }

    const wantLlm = Boolean(chkLlm && chkLlm.checked);
    const wantVoice = Boolean(chkVoice && chkVoice.checked && st.voice && st.voice.engine_supported !== false);
    if (!wantLlm && !wantVoice) {
      btnEnable.disabled = true;
      btnEnable.textContent = "Select At Least One Offline Feature Above";
      return;
    }

    let downloadGb = 0;
    let llmAlreadyReady = !wantLlm;
    if (wantLlm) {
      const tiers = Array.isArray(st.tiers) ? st.tiers : [];
      const selVal = modelSel ? modelSel.value : "";
      if (selVal.startsWith("file:")) {
        llmAlreadyReady = Boolean(st.engine_installed);
        if (!st.engine_installed && st.engine_auto_install_available) {
          downloadGb += Number(st.engine_download_mb || 20) / 1024;
        }
      } else {
        const tid = selVal.startsWith("tier:") ? selVal.slice(5) : (st.recommended_tier && st.recommended_tier.tier_id);
        const tObj = tiers.find((t) => t.tier_id === tid) || tiers.find((t) => t.tier_id !== "tier0_deterministic");
        if (tObj) {
          if (!tObj.already_downloaded) {
            downloadGb += Number(tObj.approx_size_gb || 0);
          }
          if (!st.engine_installed && st.engine_auto_install_available) {
            downloadGb += Number(st.engine_download_mb || 20) / 1024;
          }
          llmAlreadyReady = Boolean(tObj.already_downloaded && st.engine_installed);
        }
      }
    }

    let voiceAlreadyReady = !wantVoice;
    if (wantVoice && st.voice) {
      const vId = voiceSel ? voiceSel.value : (st.voice.active_voice_id || "voice_cohere_nano_apache");
      const vTiers = Array.isArray(st.voice.tiers) ? st.voice.tiers : [];
      const vObj = vTiers.find((v) => v.voice_id === vId) || vTiers[0];
      const vModelReady = Boolean(vObj && vObj.already_downloaded);
      const vEngReady = Boolean(st.voice.engine_installed);
      voiceAlreadyReady = vModelReady && vEngReady;
      if (!vModelReady && vObj) {
        downloadGb += Number(vObj.approx_size_mb || 320) / 1024;
      }
      if (!vEngReady) {
        downloadGb += 0.018;
      }
    }

    const llmRunning = st.state === "running";
    if ((!wantLlm || llmRunning) && voiceAlreadyReady) {
      btnEnable.disabled = true;
      btnEnable.textContent = "Suggested Offline Bundle Ready";
      return;
    }

    btnEnable.disabled = false;
    if (llmAlreadyReady && voiceAlreadyReady) {
      btnEnable.textContent = "Start Offline Bundle (Already Downloaded)";
    } else {
      const sizeLabel = downloadGb >= 1.0
        ? "~" + downloadGb.toFixed(1) + " GB"
        : "~" + Math.max(20, Math.round(downloadGb * 1024)) + " MB";
      btnEnable.textContent = "Download Suggested Bundle (" + sizeLabel + ")";
    }
  }

  async function loadLocalAiStatus() {
    const sumEl = $("setup-local-ai-summary");
    const scanLineEl = $("setup-machine-scan-line");
    const headlineEl = $("setup-bundle-headline");
    const llmLblEl = $("setup-bundle-llm-label");
    const chkLlm = $("setup-bundle-include-llm");
    const chkVoice = $("setup-bundle-include-voice");
    const voiceRow = $("setup-bundle-voice-row");
    const progWrap = $("setup-local-ai-progress-wrap");
    const progEl = $("setup-local-ai-progress");
    const btnCancel = $("btn-setup-local-ai-cancel");
    const btnStop = $("btn-setup-local-ai-stop");
    const modelRow = $("setup-local-ai-model-row");
    const modelSel = $("setup-local-ai-model-select");
    try {
      const st = await api("/api/setup/local-ai");
      _lastLocalAiSnapshot = st;
      if (st.voice) {
        _renderVoiceSetupState(st.voice);
      }
      if (scanLineEl) {
        scanLineEl.textContent = _describeScannedMachine(st.hardware);
      }
      if (!sumEl) return;
      const rec = st.recommended_tier || {};
      const installed = Array.isArray(st.installed_models) ? st.installed_models : [];
      const tiers = Array.isArray(st.tiers) ? st.tiers.filter((t) => t.tier_id !== "tier0_deterministic") : [];
      const knownFiles = new Set(tiers.map((t) => t.filename));
      const customFiles = installed.filter((m) => m.filename && !knownFiles.has(m.filename));

      if (modelRow && modelSel) {
        const prevVal = modelSel.value;
        modelSel.innerHTML = "";
        tiers.forEach((t) => {
          const opt = document.createElement("option");
          opt.value = "tier:" + t.tier_id;
          const dlTag = t.already_downloaded ? " · Downloaded" : " · ~" + t.approx_size_gb + " GB";
          const recTag = t.tier_id === rec.tier_id ? " (Recommended)" : "";
          opt.textContent = t.display_name + dlTag + recTag;
          modelSel.appendChild(opt);
        });
        customFiles.forEach((m) => {
          const opt = document.createElement("option");
          opt.value = "file:" + m.filename;
          opt.textContent = "Local Model: " + m.filename + " (" + m.size_gb + " GB · Ready on disk)";
          modelSel.appendChild(opt);
        });
        if (prevVal && Array.from(modelSel.options).some((o) => o.value === prevVal)) {
          modelSel.value = prevVal;
        } else if (customFiles.length > 0 && rec.tier_id === "tier0_deterministic") {
          modelSel.value = "file:" + customFiles[0].filename;
        } else if (rec.tier_id && rec.tier_id !== "tier0_deterministic") {
          modelSel.value = "tier:" + rec.tier_id;
        } else if (tiers.length > 0) {
          modelSel.value = "tier:" + tiers[0].tier_id;
        }
      }

      const voiceSupported = Boolean(st.voice && st.voice.engine_supported !== false);
      if (voiceRow) {
        voiceRow.classList.toggle("hidden", !voiceSupported);
      }

      const isLightMachine = rec.tier_id === "tier0_deterministic" && customFiles.length === 0;
      if (!_bundleDefaultsInitialized) {
        _bundleDefaultsInitialized = true;
        if (chkLlm) chkLlm.checked = !isLightMachine;
        if (chkVoice) chkVoice.checked = voiceSupported;
      }

      if (headlineEl) {
        if (rec.tier_id === "tier2_office_box_14b") {
          headlineEl.textContent = "Suggested Bundle: Pro Accounting AI + Offline Voice Notes";
        } else if (!isLightMachine) {
          headlineEl.textContent = "Suggested Bundle: Standard Accounting AI + Offline Voice Notes";
        } else {
          headlineEl.textContent = "Suggested Bundle for This PC: Exact Math + Offline Voice Notes";
        }
      }
      if (llmLblEl) {
        const chosenTier = tiers.find((t) => modelSel && modelSel.value === "tier:" + t.tier_id) || tiers[0];
        const tName = chosenTier ? chosenTier.display_name : "Offline Accounting Assistant";
        const tSize = chosenTier ? " (~" + chosenTier.approx_size_gb + " GB)" : "";
        const lowRamNote = isLightMachine ? " — optional (16 GB+ memory recommended for fast replies)" : "";
        llmLblEl.innerHTML =
          "<strong>" + esc(tName + tSize) + "</strong> — smart payee categorization &amp; read-only Q&amp;A" + esc(lowRamNote);
      }

      sumEl.textContent = isLightMachine
        ? "We scanned your PC: built-in Exact Math ($0.00 tie-outs & tax exports) + lightweight Offline Voice Notes will run fast and lag-free here. Check the first box below only if you also want the full 5.3 GB accounting model."
        : (st.reason_plain_english || "Your computer is a great match for full private offline AI + voice notes.") + " Includes the built-in offline engine automatically.";

      _refreshSuggestedBundleCta();

      const anyDownloading = st.state === "downloading" || Boolean(st.voice && st.voice.state === "downloading");
      if (btnCancel) {
        btnCancel.classList.toggle("hidden", !anyDownloading);
      }
      if (btnStop) {
        btnStop.classList.toggle("hidden", st.state !== "running" && st.state !== "starting");
      }
      if (progWrap && progEl) {
        const active = st.state === "downloading" || st.state === "starting";
        progWrap.classList.toggle("hidden", !active);
        progEl.value = Math.max(0, Math.min(100, Number(st.percent || 0)));
      }
      if (st.message) {
        const kind = st.state === "error" ? "err" : st.state === "running" ? "ok" : "info";
        _showLocalAiStatus(kind, st.message);
      }
      if (_localAiPollTimer) {
        clearTimeout(_localAiPollTimer);
        _localAiPollTimer = null;
      }
      const voiceDownloading = Boolean(st.voice && st.voice.state === "downloading");
      if (st.state === "downloading" || st.state === "starting" || voiceDownloading) {
        _localAiPollTimer = setTimeout(() => loadLocalAiStatus(), 1200);
      } else {
        if (st.state === "running") {
          await detectLlms();
          if (_pendingChainedVoiceInstall && st.voice && !st.voice.ready) {
            const chainReq = _pendingChainedVoiceInstall;
            _pendingChainedVoiceInstall = null;
            const vRes = await api("/api/setup/local-voice/install", chainReq);
            _showVoiceSetupStatus("info", vRes.message || "Installing Offline Voice Notes...");
            _localAiPollTimer = setTimeout(() => loadLocalAiStatus(), 1000);
            return;
          }
        }
        if (st.state === "error" || st.state === "stopped") {
          _pendingChainedVoiceInstall = null;
        }
      }
    } catch (err) {
      if (sumEl) sumEl.textContent = "Could not check offline AI status: " + err.message;
    }
  }

  async function enableLocalAi() {
    const ackEl = $("setup-ack-local-download");
    const consent = Boolean(ackEl && ackEl.checked);
    const chkLlm = $("setup-bundle-include-llm");
    const chkVoice = $("setup-bundle-include-voice");
    const wantLlm = !chkLlm || chkLlm.checked;
    const wantVoice = Boolean(chkVoice && chkVoice.checked);

    const aiStatEl = $("setup-local-ai-status");
    const vStatEl = $("setup-voice-status");
    if (aiStatEl && !wantLlm) aiStatEl.classList.add("hidden");
    if (vStatEl && !wantVoice) vStatEl.classList.add("hidden");
    _pendingChainedVoiceInstall = null;

    try {
      const selEl = $("setup-voice-model-select");
      const voiceId = selEl ? selEl.value : "voice_cohere_nano_apache";
      const voiceNeedsInstall = wantVoice && !(_lastLocalAiSnapshot && _lastLocalAiSnapshot.voice && _lastLocalAiSnapshot.voice.ready);

      if (wantLlm) {
        if (voiceNeedsInstall) {
          _pendingChainedVoiceInstall = { voice_id: voiceId, consent_download: consent };
        }
        const modelSel = $("setup-local-ai-model-select");
        const payload = { consent_download: consent };
        if (modelSel && modelSel.value) {
          if (modelSel.value.startsWith("file:")) {
            payload.custom_filename = modelSel.value.slice(5);
          } else if (modelSel.value.startsWith("tier:")) {
            payload.tier_id = modelSel.value.slice(5);
          }
        }
        const res = await api("/api/setup/local-ai/enable", payload);
        _showLocalAiStatus("info", res.message || "Installing Private Offline AI...");
      } else if (voiceNeedsInstall) {
        const vRes = await api("/api/setup/local-voice/install", {
          voice_id: voiceId,
          consent_download: consent,
        });
        _showVoiceSetupStatus("info", vRes.message || "Installing Offline Voice Notes...");
      }
      await loadLocalAiStatus();
    } catch (err) {
      _pendingChainedVoiceInstall = null;
      if (wantLlm) {
        _showLocalAiStatus("warn", err.message);
      } else {
        _showVoiceSetupStatus("warn", err.message);
      }
    }
  }

  async function cancelLocalAiDownload() {
    try {
      await Promise.allSettled([
        api("/api/setup/local-ai/cancel", {}),
        api("/api/setup/local-voice/cancel", {}),
      ]);
      _showLocalAiStatus("info", "Bundle download paused — click Download Suggested Bundle anytime to resume.");
      await loadLocalAiStatus();
    } catch (err) {
      _showLocalAiStatus("err", err.message);
    }
  }

  async function stopLocalAi() {
    try {
      await api("/api/setup/local-ai/stop", {});
      _showLocalAiStatus("info", "Private Offline AI stopped. Built-in exact math remains active.");
      await loadLocalAiStatus();
    } catch (err) {
      _showLocalAiStatus("err", err.message);
    }
  }

  async function installLocalVoice() {
    const ackEl = $("setup-ack-local-download");
    const consent = Boolean(ackEl && ackEl.checked);
    const selEl = $("setup-voice-model-select");
    const voiceId = selEl ? selEl.value : "voice_cohere_nano_apache";
    try {
      const res = await api("/api/setup/local-voice/install", {
        voice_id: voiceId,
        consent_download: consent,
      });
      _showVoiceSetupStatus("info", res.message || "Installing Offline Voice Notes...");
      await loadLocalAiStatus();
    } catch (err) {
      _showVoiceSetupStatus("warn", err.message);
    }
  }

  async function cancelLocalVoiceDownload() {
    try {
      const res = await api("/api/setup/local-voice/cancel", {});
      _showVoiceSetupStatus("info", res.message || "Voice download paused.");
      await loadLocalAiStatus();
    } catch (err) {
      _showVoiceSetupStatus("err", err.message);
    }
  }

  async function removeLocalVoice() {
    try {
      const res = await api("/api/setup/local-voice/remove", {});
      _showVoiceSetupStatus("info", res.message || "Offline Voice Notes removed.");
      await loadLocalAiStatus();
    } catch (err) {
      _showVoiceSetupStatus("err", err.message);
    }
  }

  // --- Offline Voice-to-Draft Recorder & Audio File Decoder (16 kHz Mono PCM16 WAV, Zero Auto-Post) ---
  let _activeVoiceRec = null;
  let _pendingVoiceUploadTarget = "";

  function _encodeMonoFloat32ToWav16k(samplesFloat32, sampleRate) {
    const numSamples = samplesFloat32.length;
    const buffer = new ArrayBuffer(44 + numSamples * 2);
    const view = new DataView(buffer);
    const writeStr = (off, s) => {
      for (let i = 0; i < s.length; i++) view.setUint8(off + i, s.charCodeAt(i));
    };
    writeStr(0, "RIFF");
    view.setUint32(4, 36 + numSamples * 2, true);
    writeStr(8, "WAVE");
    writeStr(12, "fmt ");
    view.setUint32(16, 16, true);
    view.setUint16(20, 1, true);
    view.setUint16(22, 1, true);
    view.setUint32(24, sampleRate, true);
    view.setUint32(28, sampleRate * 2, true);
    view.setUint16(32, 2, true);
    view.setUint16(34, 16, true);
    writeStr(36, "data");
    view.setUint32(40, numSamples * 2, true);
    let offset = 44;
    for (let i = 0; i < numSamples; i++) {
      const s = Math.max(-1, Math.min(1, samplesFloat32[i]));
      view.setInt16(offset, s < 0 ? s * 0x8000 : s * 0x7fff, true);
      offset += 2;
    }
    return new Blob([buffer], { type: "audio/wav" });
  }

  function _downsampleFloat32(chunks, inRate, outRate) {
    let totalLen = 0;
    for (const c of chunks) totalLen += c.length;
    if (totalLen === 0) return new Float32Array(0);
    const merged = new Float32Array(totalLen);
    let pos = 0;
    for (const c of chunks) {
      merged.set(c, pos);
      pos += c.length;
    }
    if (inRate === outRate) return merged;
    const ratio = inRate / outRate;
    const outLen = Math.max(1, Math.round(totalLen / ratio));
    const out = new Float32Array(outLen);
    for (let i = 0; i < outLen; i++) {
      const srcPos = i * ratio;
      const idx = Math.floor(srcPos);
      const frac = srcPos - idx;
      const a = merged[Math.min(idx, totalLen - 1)];
      const b = merged[Math.min(idx + 1, totalLen - 1)];
      out[i] = a + (b - a) * frac;
    }
    return out;
  }

  async function _sendWavBlobForDraft(wavBlob, targetId) {
    const revEl = $("voice-review-" + targetId);
    const wrapSplit = targetId === "split-voice-note" ? $("split-voice-note-wrap") : null;
    if (wrapSplit) wrapSplit.classList.remove("hidden");
    if (revEl) {
      revEl.className = "banner banner-info mb-10";
      revEl.textContent = "Transcribing privately on your computer...";
      revEl.classList.remove("hidden");
    }
    try {
      const resp = await fetch("/api/voice/transcribe", {
        method: "POST",
        headers: {
          "Content-Type": "audio/wav",
          "X-LocalCPA-Token": SESSION_TOKEN,
        },
        body: wavBlob,
      });
      const data = await resp.json();
      if (!resp.ok || !data.ok) {
        throw new Error(data.error || ("Voice transcription failed (HTTP " + resp.status + ")"));
      }
      const box = $(targetId);
      const heard = String(data.text || "").trim();
      if (!heard) {
        throw new Error("We didn't catch any spoken words — try speaking a little closer to the microphone.");
      }
      if (box) {
        const cur = String(box.value || "").trim();
        const sep = box.tagName === "INPUT" ? " " : "\n";
        box.value = cur ? (cur + sep + heard) : heard;
        box.focus();
      }
      if (revEl) {
        revEl.className = "banner banner-ok mb-10";
        revEl.textContent = data.review_warning || "Draft inserted below — please double-check all numbers before submitting.";
      }
    } catch (err) {
      if (revEl) {
        revEl.className = "banner banner-warn mb-10";
        revEl.textContent = err.message;
      }
    }
  }

  async function _stopActiveVoiceRecording(shouldTranscribe) {
    const rec = _activeVoiceRec;
    if (!rec) return;
    _activeVoiceRec = null;
    if (rec.timerId) clearInterval(rec.timerId);
    try {
      if (rec.processor) rec.processor.disconnect();
      if (rec.source) rec.source.disconnect();
    } catch (_e) { /* ignore */ }
    try {
      if (rec.stream) rec.stream.getTracks().forEach((t) => t.stop());
    } catch (_e) { /* ignore */ }
    try {
      if (rec.audioCtx && rec.audioCtx.state !== "closed") await rec.audioCtx.close();
    } catch (_e) { /* ignore */ }

    if (rec.btn) {
      rec.btn.classList.remove("recording");
      rec.btn.textContent = rec.origLabel;
    }
    if (rec.liveEl) rec.liveEl.classList.add("hidden");

    if (shouldTranscribe) {
      const pcm16k = _downsampleFloat32(rec.chunks, rec.sampleRate, 16000);
      if (pcm16k.length < 4000) {
        const revEl = $("voice-review-" + rec.targetId);
        if (revEl) {
          revEl.className = "banner banner-warn mb-10";
          revEl.textContent = "Recording was under 0.25 seconds — click Speak and talk clearly, then click Stop & Review.";
          revEl.classList.remove("hidden");
        }
        return;
      }
      const wavBlob = _encodeMonoFloat32ToWav16k(pcm16k, 16000);
      await _sendWavBlobForDraft(wavBlob, rec.targetId);
    }
  }

  async function _toggleVoiceRecording(btn, targetId) {
    if (_activeVoiceRec) {
      const sameTarget = _activeVoiceRec.targetId === targetId;
      await _stopActiveVoiceRecording(true);
      if (sameTarget) return;
    }
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
      const revEl = $("voice-review-" + targetId);
      if (revEl) {
        revEl.className = "banner banner-warn mb-10";
        revEl.textContent = "Microphone access is unavailable in this window — use 'Upload Audio Note' or system dictation.";
        revEl.classList.remove("hidden");
      }
      return;
    }
    const AudioCtx = window.AudioContext || window.webkitAudioContext;
    let stream = null;
    try {
      stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      const audioCtx = new AudioCtx();
      const source = audioCtx.createMediaStreamSource(stream);
      const processor = audioCtx.createScriptProcessor(4096, 1, 1);
      const chunks = [];
      const liveEl = document.querySelector('[data-voice-live="' + targetId + '"]');
      const timerEl = document.querySelector('[data-voice-timer="' + targetId + '"]');
      const meterEl = document.querySelector('[data-voice-meter="' + targetId + '"]');
      const hearEl = document.querySelector('[data-voice-hear="' + targetId + '"]');

      processor.onaudioprocess = (ev) => {
        const ch0 = ev.inputBuffer.getChannelData(0);
        chunks.push(new Float32Array(ch0));
        let sumSq = 0;
        for (let i = 0; i < ch0.length; i++) sumSq += ch0[i] * ch0[i];
        const rms = Math.sqrt(sumSq / Math.max(1, ch0.length));
        const lvl = Math.min(100, Math.round(rms * 450));
        if (meterEl) meterEl.value = lvl;
        if (hearEl) hearEl.textContent = lvl >= 6 ? "We hear you" : "Speak up slightly";
      };
      source.connect(processor);
      processor.connect(audioCtx.destination);

      const origLabel = btn.textContent;
      btn.classList.add("recording");
      btn.textContent = "Stop & Review";
      if (liveEl) liveEl.classList.remove("hidden");
      const startedAt = Date.now();
      const timerId = setInterval(() => {
        const sec = Math.min(60, Math.floor((Date.now() - startedAt) / 1000));
        if (timerEl) timerEl.textContent = "0:" + String(sec).padStart(2, "0") + " / 1:00";
        if (sec >= 60) {
          _stopActiveVoiceRecording(true);
        }
      }, 250);

      _activeVoiceRec = {
        targetId,
        btn,
        origLabel,
        stream,
        audioCtx,
        source,
        processor,
        chunks,
        sampleRate: audioCtx.sampleRate || 48000,
        liveEl,
        timerId,
      };
    } catch (err) {
      if (stream) stream.getTracks().forEach((t) => t.stop());
      const revEl = $("voice-review-" + targetId);
      if (revEl) {
        revEl.className = "banner banner-warn mb-10";
        revEl.textContent = "Could not access microphone (" + err.message + "). You can allow microphone access or click 'Upload Voice Memo'.";
        revEl.classList.remove("hidden");
      }
    }
  }

  async function _decodeUploadedAudioFileToWav16k(file) {
    const arrBuf = await file.arrayBuffer();
    const AudioCtx = window.AudioContext || window.webkitAudioContext;
    const ctx = new AudioCtx();
    try {
      const decoded = await ctx.decodeAudioData(arrBuf.slice(0));
      const chCount = decoded.numberOfChannels || 1;
      const len = decoded.length;
      const mono = new Float32Array(len);
      for (let c = 0; c < chCount; c++) {
        const cd = decoded.getChannelData(c);
        for (let i = 0; i < len; i++) mono[i] += cd[i] / chCount;
      }
      const resampled = _downsampleFloat32([mono], decoded.sampleRate, 16000);
      return _encodeMonoFloat32ToWav16k(resampled, 16000);
    } finally {
      try { await ctx.close(); } catch (_e) { /* ignore */ }
    }
  }

  function bindVoiceDraftControls() {
    document.querySelectorAll(".btn-voice-record").forEach((btn) => {
      btn.addEventListener("click", () => {
        const targetId = btn.getAttribute("data-voice-target") || "";
        if (targetId) _toggleVoiceRecording(btn, targetId);
      });
    });
    const fileInp = $("voice-hidden-file-input");
    document.querySelectorAll(".btn-voice-upload").forEach((btn) => {
      btn.addEventListener("click", () => {
        const targetId = btn.getAttribute("data-voice-target") || "";
        if (!targetId || !fileInp) return;
        _pendingVoiceUploadTarget = targetId;
        fileInp.value = "";
        fileInp.click();
      });
    });
    if (fileInp) {
      fileInp.addEventListener("change", async () => {
        const f = fileInp.files && fileInp.files[0];
        const targetId = _pendingVoiceUploadTarget;
        if (!f || !targetId) return;
        try {
          const wavBlob = await _decodeUploadedAudioFileToWav16k(f);
          await _sendWavBlobForDraft(wavBlob, targetId);
        } catch (err) {
          const revEl = $("voice-review-" + targetId);
          if (revEl) {
            revEl.className = "banner banner-warn mb-10";
            revEl.textContent = "Could not read audio file (" + err.message + "). Try a standard .wav, .m4a, or .mp3 recording.";
            revEl.classList.remove("hidden");
          }
        }
      });
    }
  }

  async function runSetupAction(endpoint) {
    const ackEl = $("setup-ack-cloud");
    const ack = Boolean(ackEl && ackEl.checked);
    if (!ack) {
      showSetupResult("warn", "Please check the IRC § 7216 cloud-disclosure acknowledgement box first.");
      return;
    }
    try {
      const res = await api(endpoint, { acknowledge_cloud_egress: true });
      if (endpoint === "/api/setup/claude") {
        showSetupResult(
          "ok",
          "Connected Claude Desktop (" + (res.config_path || "") + "). " + (res.restart_instruction || "Quit and reopen Claude Desktop.")
        );
      } else {
        showSetupResult(
          "ok",
          "Created safe Claude Code sandbox at " + (res.sandbox_dir || "") + ". Open your terminal there and run plain `claude` (never use --dangerously-skip-permissions)."
        );
      }
      await loadSetupDoctor();
    } catch (err) {
      showSetupResult("err", err.message);
    }
  }

  async function checkDesktopShutdownSupport() {
    try {
      const r = await fetch("/api/health", { credentials: "same-origin" });
      if (!r.ok) return;
      const h = await r.json();
      const btnStop = $("btn-stop-server");
      if (btnStop && h && h.allow_shutdown) {
        btnStop.classList.remove("hidden");
      }
    } catch (_e) {
      /* ignore */
    }
  }

  async function boot() {
    bindEvents();
    updateClientVisibility();
    await Promise.all([loadFirmOverview(), initCalcTab(), detectLlms(), checkDesktopShutdownSupport(), loadLocalAiStatus()]);
    let savedSlug = "";
    try {
      savedSlug = sessionStorage.getItem("local_cpa_active_slug") || "";
    } catch (_e) {
      savedSlug = "";
    }
    if (savedSlug && STATE.workspaces.some((w) => w.slug === savedSlug)) {
      await selectWorkspace(savedSlug);
    } else if (STATE.workspaces.some((w) => w.slug === "apex-plumbing-demo")) {
      await selectWorkspace("apex-plumbing-demo");
    } else if (STATE.workspaces.length === 1) {
      await selectWorkspace(STATE.workspaces[0].slug);
    }
  }

  document.addEventListener("DOMContentLoaded", boot);
})();
