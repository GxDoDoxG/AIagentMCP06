// api_qa.js  問 API 頁：AI 回答 (背景跑，每 0.5 秒問一次進度) 或關鍵字找 (馬上回)
(function () {
  var URLS = window.QA_URLS, csrf = document.body.dataset.csrf;
  var input = document.getElementById("qa-input"), result = document.getElementById("qa-result");
  var consoleBox = document.getElementById("qa-console"), since = 0, timer = null;

  function post(url, body) {
    return fetch(url, { method: "POST", credentials: "same-origin",
                        headers: { "Content-Type": "application/json", "X-CSRF": csrf }, body: JSON.stringify(body) })
      .then(function (r) { return r.json().then(function (d) { return { ok: r.ok, d: d }; }); });
  }
  function busy(on) {
    input.disabled = on;
    document.getElementById("qa-ask").disabled = on;
    document.getElementById("qa-search").disabled = on;
  }
  function poll() {
    fetch(URLS.poll + "?since=" + since, { credentials: "same-origin" }).then(function (r) { return r.json(); }).then(function (d) {
      (d.console || []).forEach(function (line) { consoleBox.textContent += line + "\n"; });
      consoleBox.scrollTop = consoleBox.scrollHeight;
      if (d.next !== undefined) since = d.next;
      if (d.result && !d.running) {
        clearInterval(timer);
        timer = null;
        result.textContent = d.result.text;
        busy(false);
      }
    });
  }
  document.getElementById("qa-form").addEventListener("submit", function (e) {
    e.preventDefault();
    var q = input.value.trim();
    if (!q || timer) return;
    result.textContent = "AI 正在找相關的 API…";
    consoleBox.textContent += "\n> " + q + "\n";
    busy(true);
    post(URLS.ask, { question: q }).then(function (res) {
      if (!res.ok) { result.textContent = res.d.error || "送出失敗"; busy(false); return; }
      since = 0;
      timer = setInterval(poll, 500);
    });
  });
  document.getElementById("qa-search").addEventListener("click", function () {
    var q = input.value.trim();
    if (!q || timer) return;
    busy(true);
    post(URLS.search, { question: q }).then(function (res) {
      result.textContent = res.ok ? res.d.text : (res.d.error || "找不到");
      busy(false);
    });
  });
})();