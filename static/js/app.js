// app.js  每一頁都用：亮色 / 深色切換、送出表單前確認 (所有新增、修改、刪除都要確認)
(function () {
  var toggle = document.getElementById("theme-toggle");
  if (toggle) {
    toggle.addEventListener("click", function () {
      var next = document.documentElement.dataset.bsTheme === "dark" ? "light" : "dark";
      document.documentElement.dataset.bsTheme = next;
      try { localStorage.setItem("theme", next); } catch (e) {}
    });
  }
  // POST 表單送出前都要確認；data-confirm 是確認的文字，data-no-confirm 的不用確認 (登入、選小組…)
  document.addEventListener("submit", function (event) {
    var form = event.target;
    if ((form.method || "").toLowerCase() !== "post" || form.hasAttribute("data-no-confirm")) return;
    var text = form.getAttribute("data-confirm") || "確定要送出嗎？";
    if (!window.confirm(text)) event.preventDefault();
  }, true);
})();
