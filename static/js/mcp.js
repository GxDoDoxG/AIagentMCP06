// mcp.js  聊天頁：送出 → 每 0.5 秒問一次進度 (console)、中途的問題、最後的結果
//         ↑ ↓ (按鈕或鍵盤)：叫出之前送出的句子；回答問題的框也可以用鍵盤 ↑ ↓ (兩個框共用同一份紀錄)
//         右邊「驗證流程」：console 每印一步 ([3] LLM 選工具 (1.2 秒)：…)，就把 data-match 對得上的那一格換成結果
//         MCP 工具回傳的圖表 (result.charts，格式見 charts.py)：時間軸自己用 SVG 畫，其他的用 Chart.js
(function () {
  var URLS = window.MCP_URLS, csrf = document.body.dataset.csrf;
  var log = document.getElementById("chat-log"), consoleBox = document.getElementById("console");
  var input = document.getElementById("chat-input"), qBox = document.getElementById("question-box");
  var qText = document.getElementById("question-text"), aInput = document.getElementById("answer-input");
  var since = 0, timer = null, shownQuestion = null;          // shownQuestion：畫面上那個問題的編號 (qid)
  var history = [];                                            // 送出過的句子和回答 (兩個框共用)
  var SHORT = ["y", "yes", "n", "no", "q", "b", "back", "取消", "cancel", "上一步", "同意"];   // 這種回答不記 (翻紀錄時只是雜訊)

  var empty = document.getElementById("chat-empty");          // 還沒聊天時的例句，送出第一句就拿掉
  var steps = document.querySelectorAll("#pipeline li[data-match]");
  var STEP_LINE = /^\s*\[\d+\]\s+(.*?)\s+\([\d.]+ 秒\)(?:：(.*))?$/;   // chat_service.step 印的格式

  // ===== 驗證流程：每一格的狀態 =====
  function setStep(li, text, kind) {
    li.querySelector(".step-state").textContent = text;
    li.classList.remove("is-running", "is-done", "is-cancelled", "is-blocked");
    if (kind) li.classList.add("is-" + kind);
  }
  function resetSteps() { steps.forEach(function (li) { setStep(li, "待執行", ""); }); }
  var PLAIN = { ok: "完成", error: "失敗", needs_clarification: "要再補充" };   // 執行那步印的是 server 的狀態，換成看得懂的
  function kindOf(detail) {
    if (/取消/.test(detail)) return "cancelled";
    if (/阻擋|失敗|error/.test(detail)) return "blocked";
    return "done";
  }
  function stepFromConsole(line) {                             // 不是「[n] 名稱 (秒)：結果」的行不管
    var m = STEP_LINE.exec(line);
    if (!m) return;
    var detail = PLAIN[m[2]] || m[2] || "完成";
    if (detail === "回上一步") {                                   // 同意嗎 回答 b：從呼叫前檢查那格開始重來
      var again = false;
      steps.forEach(function (li) {
        if (li.dataset.match === "precheck") again = true;
        if (again) setStep(li, "待執行", "");
      });
      return;
    }
    steps.forEach(function (li) {
      if ((m[1] + " ").indexOf(li.dataset.match) !== -1) setStep(li, detail, kindOf(detail));
    });
  }
  function finishSteps() {                                      // 這句跑完了，沒跑到的格子 (例如沒選工具、中途取消) 標「略過」
    steps.forEach(function (li) {
      var state = li.querySelector(".step-state").textContent;
      if (state === "待執行" || state === "等你回答") setStep(li, "略過", "");
    });
  }
  function waitingStep() {                                      // 問你問題時：下一個還沒跑的那格顯示「等你回答」
    for (var i = 0; i < steps.length; i++) {
      var state = steps[i].querySelector(".step-state").textContent;
      if (state === "待執行" || state === "等你回答") { setStep(steps[i], "等你回答", "running"); return; }
    }
  }

  function add(text, who) {
    if (empty) { empty.remove(); empty = null; }
    var div = document.createElement("div");
    div.className = "chat-msg " + who;
    div.textContent = text;
    log.appendChild(div);
    log.scrollTop = log.scrollHeight;
  }
  // ===== MCP 回傳的圖表 =====
  function css(name, fallback) {                                // Bootstrap 的顏色 (亮色 / 深色模式會自己換)
    var v = getComputedStyle(document.documentElement).getPropertyValue(name).trim();
    return v || fallback;
  }
  var KIND_COLOR = {                                           // charts.py 的 kind → 顏色
    free: ["--bs-success", "#198754"], done: ["--bs-success", "#198754"], ontime: ["--bs-success", "#198754"],
    pending: ["--bs-info", "#0dcaf0"], meeting: ["--bs-info", "#0dcaf0"],
    doing: ["--bs-primary", "#0d6efd"], event: ["--bs-primary", "#0d6efd"], value: ["--bs-primary", "#0d6efd"],
    blocked: ["--bs-warning", "#ffc107"], late: ["--bs-warning", "#ffc107"],
    overdue: ["--bs-danger", "#dc3545"], due: ["--bs-danger", "#dc3545"],
    todo: ["--bs-secondary", "#6c757d"], busy: ["--bs-secondary", "#6c757d"]
  };
  var KIND_NAME = { free: "大家都有空", event: "行程", meeting: "會議", busy: "沒空", due: "期限" };   // 時間軸的圖例
  function color(kind) { var c = KIND_COLOR[kind] || KIND_COLOR.value; return css(c[0], c[1]); }
  function toMinutes(hm) { var p = String(hm).split(":"); return Number(p[0]) * 60 + Number(p[1] || 0); }

  function svgEl(name, attrs, text) {
    var el = document.createElementNS("http://www.w3.org/2000/svg", name);
    Object.keys(attrs || {}).forEach(function (k) { el.setAttribute(k, attrs[k]); });
    if (text !== undefined) el.textContent = text;
    return el;
  }
  function textWidth(t) {                                      // 11px 字大約多寬：中文 11、英文數字 6.5
    return Array.from(String(t)).reduce(function (sum, ch) { return sum + (ch.charCodeAt(0) > 0x2e80 ? 11 : 6.5); }, 0);
  }
  function drawTimeline(c) {                                    // 時間軸：每天一列，一段一段的時間 (自己用 SVG 畫)
    var start = toMinutes(c.start), end = toMinutes(c.end), span = Math.max(end - start, 60);
    var W = 640, labelW = 86, right = 8, top = 40, rowH = 26, plotW = W - labelW - right;
    var H = top + rowH * c.rows.length + 30;
    var x = function (hm) { return labelW + Math.min(Math.max(toMinutes(hm) - start, 0), span) * plotW / span; };
    var ink = css("--bs-body-color", "#212529"), faint = css("--bs-secondary-color", "#6c757d");
    var svg = svgEl("svg", { viewBox: "0 0 " + W + " " + H, width: "100%", role: "img", "aria-label": c.title });
    svg.appendChild(svgEl("text", { x: 0, y: 14, fill: ink, "font-weight": "bold", "font-size": 13 }, c.title));
    var step = span > 600 ? 120 : 60;                           // 超過 10 小時每 2 小時一格
    for (var m = Math.ceil(start / step) * step; m <= end; m += step) {
      var hx = labelW + (m - start) * plotW / span;
      svg.appendChild(svgEl("line", { x1: hx, x2: hx, y1: top - 6, y2: top + rowH * c.rows.length, stroke: css("--bs-border-color", "#dee2e6") }));
      svg.appendChild(svgEl("text", { x: hx, y: top - 10, fill: faint, "font-size": 11, "text-anchor": "middle" }, String(m / 60).padStart(2, "0")));
    }
    var used = {};
    c.rows.forEach(function (r, i) {
      var y = top + i * rowH;
      svg.appendChild(svgEl("text", { x: 0, y: y + 17, fill: ink, "font-size": 12 }, r.label));
      svg.appendChild(svgEl("rect", { x: labelW, y: y + 4, width: plotW, height: rowH - 8, rx: 3, fill: css("--bs-tertiary-bg", "#f8f9fa") }));
      (r.segments || []).forEach(function (sg) {
        var x1 = x(sg.from), w = Math.max(x(sg.to) - x1, 2);
        var g = svgEl("g");
        g.appendChild(svgEl("title", {}, sg.text || (sg.from + "~" + sg.to)));
        g.appendChild(svgEl("rect", { x: x1, y: y + 4, width: w, height: rowH - 8, rx: 3, fill: color(sg.kind) }));
        var label = [sg.text || "", String(sg.text || "").split(" ").slice(1).join(" ")]   // 整段放不下就只寫名稱
          .filter(function (t) { return t && textWidth(t) + 8 < w; })[0];
        if (label) g.appendChild(svgEl("text", { x: x1 + 4, y: y + 17, fill: "#fff", "font-size": 11 }, label));
        svg.appendChild(g);
        used[sg.kind] = true;
      });
      (r.marks || []).forEach(function (mk) {                    // 期限：一個菱形
        var mx = Math.min(x(mk.at), labelW + plotW - 6), my = y + rowH / 2;
        var g = svgEl("g");
        g.appendChild(svgEl("title", {}, mk.text));
        g.appendChild(svgEl("polygon", { points: [mx, my - 7, mx + 6, my, mx, my + 7, mx - 6, my].join(" "), fill: color(mk.kind) }));
        svg.appendChild(g);
        used[mk.kind] = true;
      });
      if (!(r.segments || []).length && !(r.marks || []).length) {
        svg.appendChild(svgEl("text", { x: labelW + 6, y: y + 17, fill: faint, "font-size": 11 }, "(沒有)"));
      }
    });
    var lx = labelW;                                            // 圖例
    Object.keys(used).forEach(function (k) {
      svg.appendChild(svgEl("rect", { x: lx, y: H - 18, width: 12, height: 12, rx: 2, fill: color(k) }));
      svg.appendChild(svgEl("text", { x: lx + 16, y: H - 8, fill: ink, "font-size": 11 }, KIND_NAME[k] || k));
      lx += 30 + (KIND_NAME[k] || k).length * 12;
    });
    return svg;
  }

  function chartConfig(c) {                                     // 其他圖：交給 Chart.js
    var ink = css("--bs-body-color", "#212529"), grid = css("--bs-border-color", "#dee2e6");
    var unit = c.unit || "";
    var plugins = { title: { display: true, text: c.title, color: ink, font: { size: 13 } },
                    legend: { position: "bottom", labels: { color: ink } } };
    if (c.type === "donut") {
      var total = c.parts.reduce(function (a, p) { return a + p.value; }, 0) || 1;
      plugins.tooltip = { callbacks: { label: function (ctx) {
        return ctx.label + "：" + ctx.raw + " " + unit + " (" + Math.round(ctx.raw * 100 / total) + "%)"; } } };
      return { type: "doughnut", options: { responsive: true, maintainAspectRatio: false, plugins: plugins },
               data: { labels: c.parts.map(function (p) { return p.name; }),
                       datasets: [{ data: c.parts.map(function (p) { return p.value; }),
                                    backgroundColor: c.parts.map(function (p) { return color(p.kind); }) }] } };
    }
    var stacked = c.type === "stacked_bar";
    var datasets = stacked
      ? c.series.map(function (sr) { return { label: sr.name, data: sr.values, backgroundColor: color(sr.kind) }; })
      : [{ label: c.title, data: c.values, backgroundColor: color("value") }];
    if (!stacked) plugins.legend = { display: false };
    var xAxis = { stacked: stacked, beginAtZero: true, ticks: { precision: 0, color: ink }, grid: { color: grid } };
    if (unit === "%") { xAxis.max = 100; xAxis.ticks.callback = function (v) { return v + "%"; }; }
    return { type: "bar",
             data: { labels: c.labels, datasets: datasets },
             options: { indexAxis: "y", responsive: true, maintainAspectRatio: false, plugins: plugins,
                        scales: { x: xAxis, y: { stacked: stacked, ticks: { color: ink }, grid: { display: false } } } } };
  }
  function isEmpty(c) {
    if (c.type === "donut") return !c.parts.some(function (p) { return p.value; });
    if (c.type === "stacked_bar") return !c.series.some(function (sr) { return sr.values.some(Number); });
    if (c.type === "bar") return !c.values.some(Number);
    return false;
  }
  function drawCharts(list) {
    if (!list || !list.length) return;
    var box = document.createElement("div");
    box.className = "chat-msg bot chat-charts";
    log.appendChild(box);                                       // 先放進頁面，Chart.js 才量得到寬度
    list.forEach(function (c) {
      var item = document.createElement("div");
      item.className = "chat-chart mb-3";
      if (c.type === "timeline") {
        item.appendChild(drawTimeline(c));
      } else if (isEmpty(c)) {
        item.textContent = c.title + "：還沒有資料";
      } else if (window.Chart) {
        var n = c.type === "donut" ? 6 : c.labels.length;
        item.style.height = (c.type === "donut" ? 260 : 90 + 34 * n) + "px";
        var canvas = document.createElement("canvas");
        item.appendChild(canvas);
        box.appendChild(item);
        try { new window.Chart(canvas, chartConfig(c)); }
        catch (e) { item.textContent = c.text || c.title; }     // 畫不出來就顯示文字長條
        return;
      } else {                                                  // Chart.js 載不到 (例如沒網路)：顯示文字長條
        var pre = document.createElement("pre");
        pre.className = "mb-0";
        pre.textContent = c.text || c.title;
        item.appendChild(pre);
      }
      box.appendChild(item);
    });
    log.scrollTop = log.scrollHeight;
  }

  function post(url, body) {
    return fetch(url, { method: "POST", credentials: "same-origin",
                        headers: { "Content-Type": "application/json", "X-CSRF": csrf }, body: JSON.stringify(body) })
      .then(function (r) { return r.json().then(function (d) { return { ok: r.ok, d: d }; }); });
  }
  function busy(on) {
    input.disabled = on;
    document.querySelectorAll("#chat-form button").forEach(function (b) { b.disabled = on; });
  }

  // 歷史紀錄：只放在這一頁 (重新整理就清掉)，匿名反映的內容不會留在瀏覽器裡
  // 每個框自己記翻到第幾筆 (box.pos) 和翻之前正在打的字 (box.draft)；pos = history.length 代表正在打新的
  function remember(text) {
    text = String(text || "").trim();
    if (text && SHORT.indexOf(text.toLowerCase()) === -1 && history[history.length - 1] !== text) history.push(text);
    input.pos = aInput.pos = history.length;                   // 送出 / 回答之後，兩個框都從最新的開始翻
    input.draft = aInput.draft = "";
  }
  function recall(box, step) {
    if (box.disabled || box.type === "password" || !history.length) return;   // 問密碼時不翻歷史
    if (box.pos === undefined) box.pos = history.length;
    if (box.pos === history.length) box.draft = box.value;     // 往上翻之前先記住正在打的字，翻回最下面再還原
    box.pos = Math.min(history.length, Math.max(0, box.pos + step));
    box.value = box.pos === history.length ? (box.draft || "") : history[box.pos];
    box.focus();
    box.setSelectionRange(box.value.length, box.value.length);
  }
  [input, aInput].forEach(function (box) {
    box.addEventListener("keydown", function (e) {
      if (e.isComposing || e.keyCode === 229) return;         // 注音選字時的上下鍵留給輸入法
      if (e.key === "ArrowUp") { e.preventDefault(); recall(box, -1); }
      else if (e.key === "ArrowDown") { e.preventDefault(); recall(box, 1); }
    });
  });
  document.getElementById("history-prev").addEventListener("click", function () { recall(input, -1); });
  document.getElementById("history-next").addEventListener("click", function () { recall(input, 1); });

  function poll() {
    fetch(URLS.poll + "?since=" + since, { credentials: "same-origin" }).then(function (r) { return r.json(); }).then(function (d) {
      (d.console || []).forEach(function (line) { consoleBox.textContent += line + "\n"; stepFromConsole(line); });
      consoleBox.scrollTop = consoleBox.scrollHeight;
      if (d.next !== undefined) since = d.next;
      if (d.question && d.qid !== shownQuestion) {             // 用編號比：同一句話連問兩次也會顯示
        shownQuestion = d.qid;
        qText.textContent = d.question;
        aInput.type = d.secret ? "password" : "text";           // 問密碼：打的字顯示成 ***
        aInput.autocomplete = d.secret ? "new-password" : "off";
        qBox.classList.remove("d-none");
        waitingStep();
        aInput.value = "";
        aInput.pos = history.length;                            // 新的問題：從最新的紀錄開始翻
        aInput.draft = "";
        aInput.focus();
      } else if (!d.question) {
        qBox.classList.add("d-none");
        shownQuestion = null;
      }
      if (d.result && !d.running) {
        clearInterval(timer);
        timer = null;
        add(d.result.text || d.result.reply || "(沒有結果)", "bot");
        drawCharts(d.result.charts);
        switched(d.result.switch_group);
        finishSteps();
        busy(false);
        input.focus();
      }
    });
  }

  document.getElementById("chat-form").addEventListener("submit", function (e) {
    e.preventDefault();
    var text = input.value.trim();
    if (!text || timer) return;
    add(text, "user");
    remember(text);                                             // 連續送同一句只記一次
    input.value = "";
    consoleBox.textContent += "\n> " + text + "\n";
    resetSteps();
    busy(true);
    post(URLS.send, { message: text }).then(function (res) {
      if (!res.ok) { add(res.d.error || "送出失敗", "bot"); busy(false); return; }
      since = 0;
      timer = setInterval(poll, 500);
    });
  });
  function answer(value) {
    var secret = aInput.type === "password";
    if (!secret) remember(value);                               // 回答也記起來 (y、n、取消這種不記；密碼不記)
    qBox.classList.add("d-none");                               // 先收起來；下一個問題 poll 到就會再打開
    post(URLS.answer, { answer: value });
    consoleBox.textContent += "  (回答) " + (secret ? (value ? "******" : "(沒有輸入)") : value) + "\n";
    aInput.value = "";
    aInput.type = "text";
  }
  // 聊天裡換了小組 (換小組、建立小組)：上面的小組選單換成新的名字 (清單重新整理後才會有新建的小組)
  function switched(group) {
    if (!group || group.applied !== true) return;
    var button = document.querySelector(".navbar .dropdown > .dropdown-toggle");
    if (button) button.textContent = group.name;
    add("已經換到「" + group.name + "」，接下來的對話都在這一組 (上面的小組清單重新整理後會更新)", "bot");
  }
  document.getElementById("answer-form").addEventListener("submit", function (e) { e.preventDefault(); answer(aInput.value); });
  document.getElementById("cancel-btn").addEventListener("click", function () { answer("取消"); });
})();
