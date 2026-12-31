/* MX-EA-LINE-01 Stage A Offline LIFF Dashboard Prototype
 * Zero external CDN calls. All server-side mutations require verified LIFF session + CSRF (no-store).
 */
(function () {
  "use strict";

  var EMPTY_TEXT = "ยังไม่มีข้อมูล";

  var sampleAccounts = [
    {
      account_ref: "acc_demo_01",
      masked_account: "****1234",
      broker_server: "XMGlobal-MT5-Demo1",
      env: "DEMO",
      ib_status: "verified",
      selected: true,
      ea_status: "running",
      vps_status: "online",
      vps_owner_mode: "own (VPS ตัวเอง)",
      period_label: "รอบปัจจุบัน (DEMO)",
      currency: "USD",
      data_source: "offline_xm_fixture",
      heartbeat_age_s: 24,
      last_heartbeat_th: "30 ธ.ค. 2569 16:39:36 น. (TH)",
      vps_uptime_pct: 99.94,
      vps_latency_ms: 42,
      metrics: {
        equity: 10420.5,
        floating_pnl: 35.2,
        drawdown_pct: 2.4,
        open_orders: 2,
        closed_lots: 1.85,
        net_pnl: 420.5
      },
      rebates: {
        estimated_rebate_usd: 12.4,
        confirmed_rebate_usd: 8.2,
        do_not_sum: true
      }
    },
    {
      account_ref: "acc_demo_02",
      masked_account: "****1234",
      broker_server: "XMGlobal-MT5-Demo2",
      env: "DEMO",
      ib_status: "pending",
      selected: false,
      ea_status: null,
      vps_status: null,
      vps_owner_mode: "team (VPS ทีม)",
      period_label: null,
      currency: null,
      data_source: null,
      heartbeat_age_s: null,
      last_heartbeat_th: null,
      vps_uptime_pct: null,
      vps_latency_ms: null,
      metrics: {
        equity: null,
        floating_pnl: null,
        drawdown_pct: null,
        open_orders: null,
        closed_lots: null,
        net_pnl: null
      },
      rebates: {
        estimated_rebate_usd: 3.5,
        confirmed_rebate_usd: null,
        do_not_sum: true
      }
    }
  ];

  var sampleHistory = [
    {
      command_id: "cmd_000001_demo",
      masked_account: "****1234",
      command_type: "pause_new_entries",
      state: "acknowledged",
      reason: "ea_ack",
      updated_at_th: "30 ธ.ค. 2569 16:20:10 น. (TH)"
    },
    {
      command_id: "cmd_000002_demo",
      masked_account: "****1234",
      command_type: "resume_ea",
      state: "pending",
      reason: "awaiting_ea_ack",
      updated_at_th: "30 ธ.ค. 2569 16:39:10 น. (TH)"
    }
  ];

  var state = {
    activeRef: "acc_demo_01",
    forceEmpty: false,
    forceStale: false
  };

  function fmt(val, suffix) {
    if (val === null || val === undefined || Number.isNaN(val)) {
      return EMPTY_TEXT;
    }
    return String(val) + (suffix || "");
  }

  function formatThaiClock() {
    try {
      return new Intl.DateTimeFormat("th-TH", {
        timeZone: "Asia/Bangkok",
        dateStyle: "medium",
        timeStyle: "medium"
      }).format(new Date()) + " (TH)";
    } catch (_err) {
      return "เวลาไทย (UTC+7)";
    }
  }

  function activeAccount() {
    for (var i = 0; i < sampleAccounts.length; i++) {
      if (sampleAccounts[i].account_ref === state.activeRef) return sampleAccounts[i];
    }
    return sampleAccounts[0];
  }

  function setText(id, value) {
    var el = document.getElementById(id);
    if (el) el.textContent = value;
  }

  function render() {
    var acc = activeAccount();
    var empty = state.forceEmpty;
    var stale = state.forceStale || (acc.heartbeat_age_s !== null && acc.heartbeat_age_s > 180);

    var badge = document.getElementById("env-badge");
    if (badge) {
      badge.textContent = acc.env;
      badge.className = "badge " + (acc.env === "DEMO" ? "badge-demo" : "badge-live");
    }

    setText("masked-account", "บัญชี: " + (acc.masked_account || EMPTY_TEXT) + " (" + acc.broker_server + ")");
    setText("clock-th", "เวลาไทย (TH): " + formatThaiClock());

    var eaLabel = empty || !acc.ea_status ? EMPTY_TEXT : (stale ? "offline_stale (>180s)" : acc.ea_status);
    var vpsLabel = empty || !acc.vps_status ? EMPTY_TEXT : acc.vps_status;
    setText("ea-status", eaLabel);
    setText("vps-status", vpsLabel);

    var banner = document.getElementById("stale-banner");
    if (banner) {
      banner.className = stale && !empty ? "banner banner-warn" : "banner banner-warn hidden";
    }

    var m = acc.metrics;
    setText("m-equity", empty ? EMPTY_TEXT : fmt(m.equity, " USD"));
    setText("m-floating", empty ? EMPTY_TEXT : fmt(m.floating_pnl, " USD"));
    setText("m-dd", empty ? EMPTY_TEXT : fmt(m.drawdown_pct, "%"));
    setText("m-orders", empty ? EMPTY_TEXT : fmt(m.open_orders, ""));
    setText("m-lots", empty ? EMPTY_TEXT : fmt(m.closed_lots, " lots"));
    setText("m-netpnl", empty ? EMPTY_TEXT : fmt(m.net_pnl, " USD"));

    setText("r-estimated", empty ? EMPTY_TEXT : fmt(acc.rebates.estimated_rebate_usd, " USD"));
    setText("r-confirmed", empty ? EMPTY_TEXT : fmt(acc.rebates.confirmed_rebate_usd, " USD"));
    setText(
      "meta-source",
      "ช่วงเวลา/สกุลเงิน/ที่มา: " +
        (empty
          ? EMPTY_TEXT
          : (acc.period_label || EMPTY_TEXT) + " · " + (acc.currency || EMPTY_TEXT) + " · " + (acc.data_source || EMPTY_TEXT))
    );

    setText("v-status", vpsLabel);
    setText("v-owner", empty || !acc.vps_owner_mode ? EMPTY_TEXT : acc.vps_owner_mode);
    setText("v-heartbeat", empty || !acc.last_heartbeat_th ? EMPTY_TEXT : acc.last_heartbeat_th);
    setText("v-age", empty || acc.heartbeat_age_s === null ? EMPTY_TEXT : (stale ? "185+ วินาที (ข้อมูลเก่า)" : acc.heartbeat_age_s + " วินาที"));
    setText("v-uptime", empty ? EMPTY_TEXT : fmt(acc.vps_uptime_pct, "%"));
    setText("v-latency", empty ? EMPTY_TEXT : fmt(acc.vps_latency_ms, " ms"));

    var histEl = document.getElementById("history-list");
    if (histEl) {
      histEl.innerHTML = "";
      if (empty || sampleHistory.length === 0) {
        var liEmpty = document.createElement("li");
        liEmpty.className = "list-item";
        liEmpty.textContent = EMPTY_TEXT;
        histEl.appendChild(liEmpty);
      } else {
        sampleHistory.forEach(function (item) {
          var li = document.createElement("li");
          li.className = "list-item";
          li.textContent = item.command_id + " · " + item.command_type + " · " + item.state + " (" + item.masked_account + ") — " + item.updated_at_th;
          histEl.appendChild(li);
        });
      }
    }

    var accEl = document.getElementById("account-list");
    if (accEl) {
      accEl.innerHTML = "";
      sampleAccounts.forEach(function (a) {
        var box = document.createElement("div");
        box.className = "list-item";
        var btn = document.createElement("button");
        btn.type = "button";
        btn.className = "btn-secondary";
        btn.textContent = (a.account_ref === state.activeRef ? "กำลังใช้งาน: " : "สลับไปบัญชี: ") +
          a.masked_account + " [" + a.env + "] " + a.broker_server + " (IB: " + a.ib_status + ")";
        btn.addEventListener("click", function () {
          state.activeRef = a.account_ref;
          render();
        });
        box.appendChild(btn);
        accEl.appendChild(box);
      });
    }
  }

  function wireNav() {
    var btns = document.querySelectorAll(".nav-btn");
    btns.forEach(function (btn) {
      btn.addEventListener("click", function () {
        var target = btn.getAttribute("data-view");
        btns.forEach(function (b) { b.classList.remove("active"); });
        btn.classList.add("active");
        document.querySelectorAll(".view").forEach(function (v) { v.classList.remove("active"); });
        var viewEl = document.getElementById("view-" + target);
        if (viewEl) viewEl.classList.add("active");
      });
    });

    var emptyBtn = document.getElementById("btn-toggle-empty");
    if (emptyBtn) {
      emptyBtn.addEventListener("click", function () {
        state.forceEmpty = !state.forceEmpty;
        render();
      });
    }

    var staleBtn = document.getElementById("btn-toggle-stale");
    if (staleBtn) {
      staleBtn.addEventListener("click", function () {
        state.forceStale = !state.forceStale;
        render();
      });
    }

    var unlinkBtn = document.getElementById("btn-unlink-preview");
    if (unlinkBtn) {
      unlinkBtn.addEventListener("click", function () {
        setText(
          "unlink-feedback",
          "จำลองส่งคำขอยืนยัน (หมดอายุ 60 วินาที): เมื่อยืนยันและได้รับ ACK ระบบจะคืน Rich Menu เดิมเฉพาะรายคน"
        );
      });
    }
  }

  wireNav();
  render();
  setInterval(function () {
    setText("clock-th", "เวลาไทย (TH): " + formatThaiClock());
  }, 1000);
})();
