// calendar.js  主頁的日曆 (FullCalendar)
//   我的：自己的事 (紅黃綠灰)；小組：勾選的人疊在一起，每個人一種顏色，旁邊列大家都有空的時段；查別人：一個人的日曆
//   快取：一次抓「前兩個月 + 這個月 + 後兩個月」，翻到範圍外才再抓；改勾選的人就重抓
(function () {
  var el = document.getElementById("calendar");
  if (!el || !window.FullCalendar) return;
  var view = el.dataset.view;
  var PALETTE = ["#0d6efd", "#d63384", "#fd7e14", "#20c997", "#6f42c1", "#0dcaf0", "#6610f2", "#795548"];
  var colorOf = {};
  document.querySelectorAll(".person-chip").forEach(function (chip, i) {
    var color = PALETTE[i % PALETTE.length];
    chip.querySelector(".swatch").style.background = color;
    colorOf[chip.querySelector(".person-box").value] = color;
  });

  function pad(n) { return String(n).padStart(2, "0"); }
  function ymd(d) { return d.getFullYear() + "-" + pad(d.getMonth() + 1) + "-" + pad(d.getDate()); }
  function monthStart(d, offset) { return new Date(d.getFullYear(), d.getMonth() + offset, 1); }
  function people() {
    if (view === "group") {
      return Array.prototype.map.call(document.querySelectorAll(".person-box:checked"), function (b) { return b.value; });
    }
    if (view === "person") return [document.getElementById("person-select").value];
    return [];
  }

  function decorate(e) {
    var owners = e.extendedProps.owners || [];
    if (view !== "me" && owners.length) {
      var color = colorOf[owners[0]];
      if (view === "group" && color) {
        e.borderColor = color;
        e.backgroundColor = color;
        e.classNames = [];                       // 小組看法用人的顏色，不用紅黃綠
      }
      if (view === "group") e.title = owners.join("、") + "：" + e.title;
    }
    return e;
  }

  var cache = { key: null, lo: null, hi: null, events: [] };
  function load(info, success, failure) {
    var key = view + "|" + people().join(",");
    var start = ymd(info.start), end = ymd(info.end);
    if (cache.key === key && cache.lo <= start && end <= cache.hi) { success(cache.events); return; }
    var mid = new Date((info.start.getTime() + info.end.getTime()) / 2);
    var lo = ymd(monthStart(mid, -2)), hi = ymd(monthStart(mid, 3));
    if (start < lo) lo = start;
    if (end > hi) hi = end;
    if (view === "group" && people().length === 0) { success([]); return; }
    var params = new URLSearchParams({ start: lo, end: hi, view: view, people: people().join(",") });
    fetch(el.dataset.eventsUrl + "?" + params, { credentials: "same-origin" })
      .then(function (r) { return r.json().then(function (d) { return { ok: r.ok, d: d }; }); })
      .then(function (res) {
        if (!res.ok) { alert(res.d.error || "載入失敗"); failure(new Error(res.d.error)); return; }
        cache = { key: key, lo: lo, hi: hi, events: res.d.map(decorate) };
        success(cache.events);
      })
      .catch(failure);
  }

  var lastRange = null;
  function refreshFree(info) {
    var box = document.getElementById("free-list");
    if (!box) return;
    if (info) lastRange = info;
    if (!lastRange) return;
    var chosen = people();
    if (!chosen.length) { box.innerHTML = '<li class="list-group-item text-muted">請至少勾一個人</li>'; return; }
    var params = new URLSearchParams({
      start: ymd(lastRange.start), end: ymd(new Date(lastRange.end.getTime() - 86400000)), people: chosen.join(",")
    });
    fetch(el.dataset.freeUrl + "?" + params, { credentials: "same-origin" })
      .then(function (r) { return r.json(); })
      .then(function (slots) {
        if (!Array.isArray(slots)) { box.innerHTML = '<li class="list-group-item text-danger">' + (slots.error || "載入失敗") + "</li>"; return; }
        if (!slots.length) { box.innerHTML = '<li class="list-group-item text-muted">這段時間沒有大家都有空的時候</li>'; return; }
        box.innerHTML = slots.slice(0, 15).map(function (s) {
          var end = s.end.slice(11) === "00:00" && s.end.slice(0, 10) > s.start.slice(0, 10) ? "24:00" : s.end.slice(11);
          return '<li class="list-group-item">' + s.start.slice(0, 10) + " " + s.start.slice(11) + "~" + end +
                 ' <span class="text-muted">(' + s.minutes + " 分)</span></li>";
        }).join("") + (slots.length > 15 ? '<li class="list-group-item text-muted">… 還有 ' + (slots.length - 15) + " 段</li>" : "");
      });
  }

  // 那天的事：我的 → 自己的那天；小組 / 查別人 → 點到的那件事的人 (點日期是勾選的人) 的那天
  function dayPage(dateStr, who) {
    var url = el.dataset.dayUrl.replace("DATE", dateStr);
    if (view !== "me" && who && who.length) url += "?" + new URLSearchParams({ people: who.join(","), view: view });
    location.href = url;
  }
  var calendar = new FullCalendar.Calendar(el, {
    initialView: "dayGridMonth", locale: "zh-tw", firstDay: 1, height: "auto", nowIndicator: true, navLinks: true,
    headerToolbar: { left: "prev,next today", center: "title", right: "dayGridMonth,timeGridWeek,listWeek" },
    events: load,
    navLinkDayClick: function (date) { dayPage(ymd(date), people()); },
    eventClick: function (info) {
      var owners = (info.event.extendedProps.owners || []).filter(Boolean);
      dayPage(info.event.startStr.slice(0, 10), owners.length ? owners : people());
    },
    datesSet: function (info) { refreshFree(info); }
  });
  calendar.render();

  function reload() { cache.key = null; calendar.refetchEvents(); refreshFree(); }
  document.querySelectorAll(".person-box").forEach(function (b) { b.addEventListener("change", reload); });
  var select = document.getElementById("person-select");
  if (select) select.addEventListener("change", reload);
})();