// mcp.js  聊天頁：送出 → 每 0.5 秒問一次進度 (console)、中途的問題、最後的結果
(function () {
  var URLS = window.MCP_URLS, csrf = document.body.dataset.csrf;
  var log = document.getElementById("chat-log"), consoleBox = document.getElementById("console");
  var input = document.getElementById("chat-input"), qBox = document.getElementById("question-box");
  var qText = document.getElementById("question-text"), aInput = document.getElementById("answer-input");
  var since = 0, timer = null, shownQuestion = null;

  function add(text, who) {
    var div = document.createElement("div"), label = document.createElement("span");
    div.className = "chat-msg " + who;
    label.className = "who";
    label.textContent = who === "user" ? "你" : "AI 助理";
    div.appendChild(label);
    div.appendChild(document.createTextNode(text));
    var empty = document.getElementById("chat-empty");
    if (empty) empty.remove();
    log.appendChild(div);
    log.scrollTop = log.scrollHeight;
  }

  // 右側「驗證流程」：讀 console 裡的步驟行「  [3] LLM 選工具 (1.25 秒)：add_task」，把對應的步驟標成完成或停止
  var steps = Array.prototype.slice.call(document.querySelectorAll("#pipeline li"));
  var STOP_WORDS = ["已阻擋", "失敗", "取消"];
  function resetSteps() {
    steps.forEach(function (li) { li.classList.remove("is-done", "is-stop"); li.querySelector(".step-state").textContent = "待執行"; });
  }
  function markStep(line) {
    var m = /^\s*\[\d+\]\s(.+?)\s\([\d.]+ 秒\)(?:：(.*))?$/.exec(line);
    if (!m) return;
    var name = m[1], detail = (m[2] || "").trim();
    if (name.indexOf("二次確認") === 0) name = "寫入保護";
    steps.forEach(function (li) {
      if (name.indexOf(li.dataset.match) === -1) return;
      var stop = STOP_WORDS.some(function (w) { return detail.indexOf(w) !== -1; });
      li.classList.remove("is-done", "is-stop");
      li.classList.add(stop ? "is-stop" : "is-done");
      li.querySelector(".step-state").textContent = (detail || "完成").slice(0, 14);
    });
  }
  function post(url, body) {
    return fetch(url, { method: "POST", credentials: "same-origin",
                        headers: { "Content-Type": "application/json", "X-CSRF": csrf }, body: JSON.stringify(body) })
      .then(function (r) { return r.json().then(function (d) { return { ok: r.ok, d: d }; }); });
  }
  function busy(on) { input.disabled = on; document.querySelector("#chat-form button").disabled = on; }

  function poll() {
    fetch(URLS.poll + "?since=" + since, { credentials: "same-origin" }).then(function (r) { return r.json(); }).then(function (d) {
      (d.console || []).forEach(function (line) { consoleBox.textContent += line + "\n"; markStep(line); });
      consoleBox.scrollTop = consoleBox.scrollHeight;
      if (d.next !== undefined) since = d.next;
      if (d.question && d.question !== shownQuestion) {
        shownQuestion = d.question;
        qText.textContent = d.question;
        qBox.classList.remove("d-none");
        aInput.value = "";
        aInput.focus();
      } else if (!d.question) {
        qBox.classList.add("d-none");
        shownQuestion = null;
      }
      if (d.result && !d.running) {
        clearInterval(timer);
        timer = null;
        add(d.result.text || d.result.reply || "(沒有結果)", "bot");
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
    post(URLS.answer, { answer: value }).then(function () { qBox.classList.add("d-none"); });
    consoleBox.textContent += "  (回答) " + value + "\n";
  }
  document.getElementById("answer-form").addEventListener("submit", function (e) { e.preventDefault(); answer(aInput.value); });
  document.getElementById("cancel-btn").addEventListener("click", function () { answer("取消"); });
})();
