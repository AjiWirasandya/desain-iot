(function () {
  "use strict";

  const POLL_MS = 2000;
  let latestState = null;
  let settingsLoaded = false;
  let activeTab = "tab-monitor";

  function $(id) { return document.getElementById(id); }

  function fmtTime(ts) {
    if (!ts) return "-";
    const d = new Date(ts * 1000);
    return d.toLocaleTimeString("id-ID", { hour12: false }) + " (" +
      d.toLocaleDateString("id-ID", { day: "2-digit", month: "2-digit" }) + ")";
  }

  function fmtDuration(sec) {
    const s = Math.max(0, Math.round(sec || 0));
    if (s < 60) return s + " dtk";
    const m = Math.floor(s / 60);
    const rem = s % 60;
    return m + " mnt " + rem + " dtk";
  }

  function setLed(el, color) {
    if (!el) return;
    el.className = "led " + (color || "");
  }

  function showMessage(text, isError) {
    const bar = $("msg-bar");
    bar.textContent = text;
    bar.className = "xp-msg-bar" + (isError ? " error" : "");
    clearTimeout(showMessage._timer);
    showMessage._timer = setTimeout(function () {
      bar.classList.add("hidden");
    }, 6500);
  }

  async function apiJson(url, method, body) {
    const opts = {
      method: method || "GET",
      headers: { "Content-Type": "application/json" }
    };
    if (body !== undefined) opts.body = JSON.stringify(body);
    const res = await fetch(url, opts);
    const data = await res.json();
    return { status: res.status, ok: res.ok, data: data };
  }

  document.querySelectorAll(".xp-tab").forEach(function (btn) {
    btn.addEventListener("click", function () {
      const target = btn.getAttribute("data-tab");
      activeTab = target;

      document.querySelectorAll(".xp-tab").forEach(function (b) {
        b.classList.toggle("active", b === btn);
      });
      document.querySelectorAll(".xp-tab-panel").forEach(function (p) {
        p.classList.toggle("active", p.id === target);
      });

      if (target === "tab-history") fetchHistory();
      else if (target === "tab-settings" && latestState) populateSettingsForm(latestState.settings);
    });
  });

  function renderState(s) {
    latestState = s;
    const cfg = s.settings || {};

    const bMode = $("badge-mode");
    bMode.textContent = "MODE: " + s.mode;
    bMode.className = "xp-badge " + (s.mode === "AUTO" ? "ok" : "warn");

    const bNode = $("badge-node");
    if (s.node_online === true) {
      bNode.textContent = "RASPI 5 NODE: ONLINE";
      bNode.className = "xp-badge ok";
    } else if (s.node_online === false) {
      bNode.textContent = "RASPI 5 NODE: OFFLINE";
      bNode.className = "xp-badge danger";
    } else {
      bNode.textContent = "RASPI 5 NODE: MENUNGGU";
      bNode.className = "xp-badge warn";
    }

    const bMqtt = $("badge-mqtt");
    if (s.mqtt && s.mqtt.connected) {
      bMqtt.textContent = "MQTT: TERHUBUNG";
      bMqtt.className = "xp-badge ok";
    } else {
      bMqtt.textContent = "MQTT: TERPUTUS";
      bMqtt.className = "xp-badge danger";
    }

    $("estop-banner").classList.toggle("hidden", !s.emergency_stop);
    $("btn-estop-reset").classList.toggle("hidden", !s.emergency_stop);

    $("lbl-temp-high").textContent = Number(cfg.temp_high_c).toFixed(1);
    $("lbl-temp-low").textContent = Number(cfg.temp_low_c).toFixed(1);

    const tempVal = s.sensor.temperature;
    $("val-temp").textContent = tempVal !== null && tempVal !== undefined ? Number(tempVal).toFixed(1) : "--.-";

    const boxTemp = $("box-temp");
    if (!s.sensor.valid || s.sensor.stale) boxTemp.className = "lcd-box state-warn";
    else boxTemp.className = "lcd-box " + (tempVal >= cfg.temp_high_c ? "state-danger" : "state-ok");

    $("val-sensor-valid").textContent = s.sensor.ts === null
      ? "MENUNGGU"
      : (s.sensor.valid ? (s.sensor.stale ? "STALE (KADALUARSA)" : "VALID") : "INVALID");
    $("val-sensor-age").textContent = s.sensor.age_sec !== null ? s.sensor.age_sec + " dtk lalu" : "-";
    $("val-sensor-reason").textContent = s.sensor.ts === null
      ? "Menunggu data suhu DS18B20..."
      : (!s.sensor.valid
        ? "Catatan: " + s.sensor.reason
        : (s.sensor.stale
          ? "Peringatan: Tidak ada update sensor melebihi " + cfg.sensor_stale_sec + " detik."
          : "Pembacaan DS18B20 dalam kondisi aktif dan valid."));

    const ai = s.anomaly || {};
    if (ai.is_anomaly) {
      setLed($("led-ai"), "red");
      $("val-ai-status").textContent = "ANOMALI TERDETEKSI";
    } else if (s.sensor.ts === null) {
      setLed($("led-ai"), "");
      $("val-ai-status").textContent = "MENUNGGU DATA";
    } else {
      setLed($("led-ai"), "green");
      $("val-ai-status").textContent = "NORMAL";
    }
    $("val-ai-engine").textContent = ai.active_engine || "-";
    $("val-ai-score").textContent = ai.score !== undefined ? ai.score + " (" + (ai.method || "-") + ")" : "-";
    $("val-ai-reason").textContent = ai.reason || "-";

    const samples = ai.samples_collected || 0;
    const minSamples = ai.min_samples || 20;
    const pctAi = Math.min(100, Math.round((samples / Math.max(1, minSamples)) * 100));
    $("val-ai-samples").textContent = samples + " / " + minSamples;
    $("bar-ai-samples").style.width = pctAi + "%";

    $("radio-auto").checked = s.mode === "AUTO";
    $("radio-manual").checked = s.mode === "MANUAL";
    const manualAllowed = s.mode === "MANUAL" && !s.emergency_stop;
    $("btn-aerator-on").disabled = !manualAllowed;
    $("btn-aerator-off").disabled = !manualAllowed;

    const aer = s.aerator || {};
    const aerOn = aer.state === "ON";
    setLed($("led-aerator"), aerOn ? "green" : "");
    $("val-aerator-state").textContent = aer.state + " (" + (aer.source || "-") + ")";
    $("val-aerator-state").className = "tag-state " + (aerOn ? "on" : "");
    $("val-aerator-run").textContent = Math.round(aer.run_sec || 0) + " / " + (aer.max_run_sec || 600) + " dtk";
    $("val-aerator-cd").textContent = (aer.cooldown_remaining_sec || 0) > 0
      ? fmtDuration(aer.cooldown_remaining_sec)
      : "Siap";
    $("val-aerator-reason").textContent = aerOn
      ? "Kipas + Aerator aktif (" + (aer.source || "AUTO") + ")"
      : ((aer.cooldown_remaining_sec || 0) > 0 ? "Cooldown setelah timeout nyala maksimum" : "Standby");

    const mqttOk = !!(s.mqtt && s.mqtt.connected);
    setLed($("il-mqtt"), mqttOk ? "green" : "red");
    $("il-mqtt-txt").textContent = mqttOk ? "TERHUBUNG" : "TERPUTUS";

    setLed($("il-node"), s.node_online === true ? "green" : (s.node_online === false ? "red" : "amber"));
    $("il-node-txt").textContent = s.node_online === true ? "ONLINE" : (s.node_online === false ? "OFFLINE" : "MENUNGGU");

    const sensOk = s.sensor.valid && !s.sensor.stale;
    setLed($("il-sensor"), s.sensor.ts === null ? "amber" : (sensOk ? "green" : "red"));
    $("il-sensor-txt").textContent = s.sensor.ts === null ? "MENUNGGU" : (sensOk ? "VALID" : "FAIL-SAFE");

    setLed($("il-ai"), ai.is_anomaly ? "red" : "green");
    $("il-ai-txt").textContent = ai.is_anomaly ? "ANOMALI" : "NORMAL";

    const aerCd = (aer.cooldown_remaining_sec || 0) > 0;
    setLed($("il-aerator"), aerCd ? "amber" : "green");
    $("il-aerator-txt").textContent = aerCd ? "COOLDOWN" : "AMAN";

    setLed($("il-estop"), s.emergency_stop ? "red" : "green");
    $("il-estop-txt").textContent = s.emergency_stop ? "TERKUNCI" : "NORMAL";

    renderAlerts(s.alerts || []);

    $("sb-mqtt").textContent = "MQTT: " + (mqttOk ? (s.mqtt.broker + ":" + s.mqtt.port) : "Terputus");
    $("sb-node").textContent = "RasPi 5 Node: " + (s.node_online === true ? "Online" : (s.node_online === false ? "Offline" : "Menunggu"));
    $("sb-ai").textContent = "AI: " + (ai.model_ready ? "Isolation Forest Aktif" : "Warm-up (" + samples + "/" + minSamples + ")");
    $("sb-clock").textContent = "Update: " + new Date().toLocaleTimeString("id-ID", { hour12: false });

    if (!settingsLoaded) {
      populateSettingsForm(cfg);
      settingsLoaded = true;
    }
  }

  function renderAlerts(alerts) {
    const tbody = $("tbl-alerts-body");
    if (!alerts || alerts.length === 0) {
      tbody.innerHTML = '<tr><td colspan="4" class="empty-cell">Belum ada peringatan tercatat.</td></tr>';
      return;
    }
    tbody.innerHTML = alerts.map(function (a) {
      const cls = a.level === "CRITICAL" ? "lvl-crit" : (a.level === "WARNING" ? "lvl-warn" : "lvl-info");
      return "<tr><td>" + fmtTime(a.ts) + "</td><td><span class='" + cls + "'>" + a.level + "</span></td><td>" + a.category + "</td><td>" + escapeHtml(a.message) + "</td></tr>";
    }).join("");
  }

  function escapeHtml(str) {
    return String(str || "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;");
  }

  async function fetchHistory() {
    try {
      const res = await apiJson("/api/history?limit=80");
      if (!res.ok) return;
      const readings = (res.data.readings || []).slice();
      const cfg = (latestState && latestState.settings) || {};

      drawChart(
        $("chart-temp"), readings, "temperature", 20, 40, "#0054E3",
        [
          { val: Number(cfg.temp_high_c || 30.0), color: "#CC0000", label: "ON " + (cfg.temp_high_c || 30.0) + "°C" },
          { val: Number(cfg.temp_low_c || 28.5), color: "#008800", label: "OFF " + (cfg.temp_low_c || 28.5) + "°C" }
        ],
        "°C"
      );
      renderActuatorLogs(res.data.actuators || []);
    } catch (e) {
      console.error("Gagal memuat histori:", e);
    }
  }

  function renderActuatorLogs(rows) {
    const tbody = $("tbl-actuators-body");
    if (!rows || rows.length === 0) {
      tbody.innerHTML = '<tr><td colspan="7" class="empty-cell">Belum ada riwayat aksi kipas + aerator.</td></tr>';
      return;
    }
    tbody.innerHTML = rows.map(function (r) {
      return "<tr><td>" + fmtTime(r.ts) + "</td><td>" + escapeHtml(r.actuator === "AERATOR" ? "KIPAS + AERATOR" : r.actuator) + "</td><td><strong>" + escapeHtml(r.action) + "</strong></td><td>" + escapeHtml(r.source) + "</td><td>" + (r.duration_sec ? Number(r.duration_sec).toFixed(1) : "-") + "</td><td>" + escapeHtml(r.status) + "</td><td>" + escapeHtml(r.reason) + "</td></tr>";
    }).join("");
  }

  function drawChart(canvas, rows, field, minY, maxY, lineColor, thresholds, unit) {
    if (!canvas) return;
    const ctx = canvas.getContext("2d");
    const W = canvas.width;
    const H = canvas.height;
    const padL = 44, padR = 14, padT = 14, padB = 24;
    const plotW = W - padL - padR;
    const plotH = H - padT - padB;

    ctx.clearRect(0, 0, W, H);
    ctx.fillStyle = "#FFFFFF";
    ctx.fillRect(0, 0, W, H);

    ctx.strokeStyle = "#E6E6E6";
    ctx.lineWidth = 1;
    ctx.font = "11px Tahoma, sans-serif";
    ctx.fillStyle = "#444444";
    for (let i = 0; i <= 4; i++) {
      const yVal = minY + (i / 4) * (maxY - minY);
      const yPos = padT + plotH - (i / 4) * plotH;
      ctx.beginPath();
      ctx.moveTo(padL, yPos);
      ctx.lineTo(W - padR, yPos);
      ctx.stroke();
      ctx.fillText(yVal.toFixed(1), 4, yPos + 4);
    }

    function yToPx(v) {
      const clamped = Math.max(minY, Math.min(maxY, v));
      return padT + plotH - ((clamped - minY) / (maxY - minY)) * plotH;
    }

    thresholds.forEach(function (th) {
      const y = yToPx(th.val);
      ctx.save();
      ctx.setLineDash([5, 4]);
      ctx.strokeStyle = th.color;
      ctx.beginPath();
      ctx.moveTo(padL, y);
      ctx.lineTo(W - padR, y);
      ctx.stroke();
      ctx.fillStyle = th.color;
      ctx.fillText(th.label, padL + 6, y - 3);
      ctx.restore();
    });

    const pts = rows.filter(function (r) {
      return r[field] !== null && r[field] !== undefined;
    });

    if (pts.length === 0) {
      ctx.fillStyle = "#777777";
      ctx.fillText("Belum ada data untuk ditampilkan.", padL + 20, padT + plotH / 2);
      return;
    }

    ctx.strokeStyle = lineColor;
    ctx.lineWidth = 2;
    ctx.beginPath();
    pts.forEach(function (r, idx) {
      const x = pts.length === 1 ? padL + plotW / 2 : padL + (idx / (pts.length - 1)) * plotW;
      const y = yToPx(Number(r[field]));
      if (idx === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
    });
    ctx.stroke();

    pts.forEach(function (r, idx) {
      const x = pts.length === 1 ? padL + plotW / 2 : padL + (idx / (pts.length - 1)) * plotW;
      const y = yToPx(Number(r[field]));
      if (r.anomaly_flag) {
        ctx.fillStyle = "#D10000";
        ctx.beginPath();
        ctx.arc(x, y, 4.5, 0, Math.PI * 2);
        ctx.fill();
      } else {
        ctx.fillStyle = lineColor;
        ctx.beginPath();
        ctx.arc(x, y, 2.2, 0, Math.PI * 2);
        ctx.fill();
      }
    });

    const last = pts[pts.length - 1];
    ctx.fillStyle = "#111111";
    ctx.fillText("Terakhir: " + Number(last[field]).toFixed(2) + " " + unit, W - 150, padT + 12);
  }

  const SETTING_KEYS = [
    "temp_high_c", "temp_low_c", "temp_confirm_samples", "aerator_max_run_sec",
    "aerator_cooldown_sec", "sensor_stale_sec", "anomaly_min_samples",
    "anomaly_contamination", "mqtt_broker", "mqtt_port"
  ];

  function populateSettingsForm(cfg) {
    if (!cfg) return;
    SETTING_KEYS.forEach(function (k) {
      const el = $("set-" + k);
      if (el && cfg[k] !== undefined) el.value = cfg[k];
    });
  }

  $("form-settings").addEventListener("submit", async function (e) {
    e.preventDefault();
    const payload = {};
    SETTING_KEYS.forEach(function (k) {
      const el = $("set-" + k);
      if (el) payload[k] = el.value;
    });
    const res = await apiJson("/api/settings", "POST", payload);
    showMessage(res.data.message || (res.ok ? "Tersimpan" : "Gagal"), !res.ok);
    if (res.ok) {
      populateSettingsForm(res.data.settings);
      pollState();
    }
  });

  $("btn-reset-settings").addEventListener("click", async function () {
    const res = await apiJson("/api/settings/reset", "POST", {});
    showMessage(res.data.message || "Reset default", !res.ok);
    if (res.ok) {
      populateSettingsForm(res.data.settings);
      pollState();
    }
  });

  $("radio-auto").addEventListener("change", async function () {
    if (this.checked) {
      const res = await apiJson("/api/control/mode", "POST", { mode: "AUTO" });
      showMessage(res.data.message, !res.ok);
      if (res.data.state) renderState(res.data.state);
    }
  });

  $("radio-manual").addEventListener("change", async function () {
    if (this.checked) {
      const res = await apiJson("/api/control/mode", "POST", { mode: "MANUAL" });
      showMessage(res.data.message, !res.ok);
      if (res.data.state) renderState(res.data.state);
    }
  });

  $("btn-aerator-on").addEventListener("click", async function () {
    const res = await apiJson("/api/control/aerator", "POST", { state: "ON" });
    showMessage(res.data.message, !res.ok);
    if (res.data.state) renderState(res.data.state);
  });

  $("btn-aerator-off").addEventListener("click", async function () {
    const res = await apiJson("/api/control/aerator", "POST", { state: "OFF" });
    showMessage(res.data.message, !res.ok);
    if (res.data.state) renderState(res.data.state);
  });

  $("btn-estop").addEventListener("click", async function () {
    const res = await apiJson("/api/control/emergency-stop", "POST", {});
    showMessage(res.data.message, !res.ok);
    if (res.data.state) renderState(res.data.state);
  });

  $("btn-estop-reset").addEventListener("click", async function () {
    const res = await apiJson("/api/control/emergency-reset", "POST", {});
    showMessage(res.data.message, !res.ok);
    if (res.data.state) renderState(res.data.state);
  });

  $("btn-refresh-history").addEventListener("click", fetchHistory);

  async function pollState() {
    try {
      const res = await apiJson("/api/state");
      if (res.ok) {
        renderState(res.data);
        if (activeTab === "tab-history") fetchHistory();
      }
    } catch (e) {
      $("sb-mqtt").textContent = "Backend: Tidak terjangkau";
    }
  }

  pollState();
  setInterval(pollState, POLL_MS);
})();
