/* رفتارهای سمت مرورگر — فقط برای راحتی کاربر.
   هر بررسی مهمی سمت سرور هم تکرار می‌شود، چون چیزی که در مرورگر است
   قابل دستکاری است و به آن اعتماد نمی‌کنیم. */
(function () {
  "use strict";

  var FA_DIGITS = "۰۱۲۳۴۵۶۷۸۹";
  var AR_DIGITS = "٠١٢٣٤٥٦٧٨٩";

  function toLatinDigits(text) {
    if (!text) return "";
    return String(text).replace(/[۰-۹]/g, function (d) {
      return FA_DIGITS.indexOf(d);
    }).replace(/[٠-٩]/g, function (d) {
      return AR_DIGITS.indexOf(d);
    });
  }

  function toPersianDigits(text) {
    return String(text).replace(/[0-9]/g, function (d) {
      return FA_DIGITS[+d];
    });
  }

  function groupThousands(value) {
    var text = toLatinDigits(value).replace(/[^\d.\-]/g, "");
    if (!text) return "";
    var negative = text.charAt(0) === "-";
    text = text.replace(/-/g, "");
    var parts = text.split(".");
    var whole = parts[0].replace(/\B(?=(\d{3})+(?!\d))/g, ",");
    var out = parts.length > 1 ? whole + "." + parts[1] : whole;
    return (negative ? "-" : "") + out;
  }

  function parseNumber(value) {
    var text = toLatinDigits(value).replace(/,/g, "").replace(/\s/g, "");
    var n = parseFloat(text);
    return isNaN(n) ? null : n;
  }

  // ---- منوی موبایل ----
  var toggle = document.getElementById("menuToggle");
  var sidebar = document.getElementById("sidebar");
  var backdrop = document.getElementById("sidebarBackdrop");

  function closeMenu() {
    if (sidebar) sidebar.classList.remove("open");
    if (backdrop) backdrop.classList.remove("show");
  }

  if (toggle && sidebar) {
    toggle.addEventListener("click", function () {
      sidebar.classList.toggle("open");
      if (backdrop) backdrop.classList.toggle("show");
    });
  }
  if (backdrop) backdrop.addEventListener("click", closeMenu);

  // ---- بستن پیام‌ها ----
  document.querySelectorAll(".alert-close").forEach(function (btn) {
    btn.addEventListener("click", function () {
      var alert = btn.closest(".alert");
      if (alert) alert.remove();
    });
  });

  // ---- نگه‌داشتن مقدار فیلدهای قفل‌شده بین ثبت‌ها و بارگذاری دوباره ----
  document.querySelectorAll("[data-lock-field]").forEach(function (button) {
    var form = button.closest("form");
    var name = button.getAttribute("data-lock-field");
    if (!form || !name) return;
    var storageKey = "sarrafi.form-lock.v1:" +
      (form.getAttribute("data-lock-scope") || location.pathname) + ":" + name;

    function controls() {
      return Array.prototype.slice.call(form.querySelectorAll("[name='" + name + "']"))
        .filter(function (el) { return !el.hasAttribute("data-lock-hidden"); });
    }

    function currentValue(items) {
      var radios = items.filter(function (el) { return el.type === "radio"; });
      if (radios.length) {
        var checked = radios.find(function (el) { return el.checked; });
        return checked ? checked.value : "";
      }
      return items.length ? items[0].value : "";
    }

    function restoreValue(items, value) {
      if (!items.length) return false;
      var radios = items.filter(function (el) { return el.type === "radio"; });
      if (radios.length) {
        var match = radios.find(function (el) { return el.value === value; });
        if (!match) return false;
        radios.forEach(function (el) { el.checked = el === match; });
        return true;
      }
      var control = items[0];
      if (control.tagName === "SELECT" && !Array.prototype.some.call(
        control.options, function (option) { return option.value === value; }
      )) return false;
      control.value = value;
      return control.value === value;
    }

    function setLocked(locked, value) {
      var items = controls();
      if (locked) {
        var isChoice = items.some(function (el) {
          return el.tagName === "SELECT" || el.type === "radio";
        });
        items.forEach(function (el) {
          if (isChoice) el.disabled = true;
          else el.readOnly = true;
        });
        if (isChoice && !form.querySelector("[data-lock-hidden='" + name + "']")) {
          var hidden = document.createElement("input");
          hidden.type = "hidden";
          hidden.name = name;
          hidden.value = value;
          hidden.setAttribute("data-lock-hidden", name);
          form.appendChild(hidden);
        }
        button.dataset.locked = "1";
        button.textContent = "🔒";
        button.setAttribute("aria-pressed", "true");
        button.setAttribute("aria-label", "بازکردن قفل " + button.dataset.lockLabel);
        button.title = "قفل شده؛ برای تغییر باز کنید";
      } else {
        items.forEach(function (el) {
          el.disabled = false;
          el.readOnly = false;
        });
        form.querySelectorAll("[data-lock-hidden='" + name + "']").forEach(function (el) {
          el.remove();
        });
        button.dataset.locked = "0";
        button.textContent = "🔓";
        button.setAttribute("aria-pressed", "false");
        button.setAttribute("aria-label", "قفل کردن " + button.dataset.lockLabel);
        button.title = "ثابت نگه‌داشتن این مقدار";
      }
    }

    try {
      var saved = JSON.parse(localStorage.getItem(storageKey) || "null");
      if (saved && saved.locked && restoreValue(controls(), String(saved.value))) {
        setLocked(true, String(saved.value));
      }
    } catch (e) { /* حافظه مرورگر در دسترس نیست؛ فرم همچنان قابل استفاده است */ }

    button.addEventListener("click", function () {
      if (button.dataset.locked === "1") {
        try { localStorage.removeItem(storageKey); } catch (e) { /* اختیاری */ }
        setLocked(false);
        return;
      }
      var value = currentValue(controls());
      try { localStorage.setItem(storageKey, JSON.stringify({ locked: true, value: value })); }
      catch (e) { /* قفل تا پایان این صفحه کار می‌کند */ }
      setLocked(true, value);
    });
  });

  // ---- ظاهر خواناتر گزارش‌ها و فهرست طرف‌حساب‌ها ----
  var displayControls = document.querySelector("[data-report-display]");
  if (displayControls) {
    var fontSelect = displayControls.querySelector("[data-display-font]");
    var sizeSelect = displayControls.querySelector("[data-display-size]");
    var fonts = {
      latin: '"Segoe UI", Arial, Tahoma, sans-serif',
      tahoma: 'Tahoma, "Segoe UI", sans-serif',
      vazir: 'Vazirmatn, Tahoma, sans-serif'
    };
    var preference = {};
    try { preference = JSON.parse(localStorage.getItem("sarrafi.report-display.v1") || "{}"); }
    catch (e) { preference = {}; }
    var family = fonts[preference.font] ? preference.font : "latin";
    var size = ["13", "14", "16"].indexOf(String(preference.size)) >= 0 ? String(preference.size) : "14";
    document.body.classList.add("report-font-adjustable");
    document.body.style.setProperty("--report-font", fonts[family]);
    document.body.style.setProperty("--report-font-size", size + "px");
    fontSelect.value = family;
    sizeSelect.value = size;
    function saveDisplayPreference() {
      family = fonts[fontSelect.value] ? fontSelect.value : "latin";
      size = ["13", "14", "16"].indexOf(sizeSelect.value) >= 0 ? sizeSelect.value : "14";
      document.body.style.setProperty("--report-font", fonts[family]);
      document.body.style.setProperty("--report-font-size", size + "px");
      try {
        localStorage.setItem("sarrafi.report-display.v1", JSON.stringify({ font: family, size: size }));
      } catch (e) { /* انتخاب تا پایان این صفحه اعمال می‌شود */ }
    }
    fontSelect.addEventListener("change", saveDisplayPreference);
    sizeSelect.addEventListener("change", saveDisplayPreference);
  }

  // ---- پنجره ارسال PDF گزارش به ایمیل ----
  document.addEventListener("click", function (event) {
    var opener = event.target.closest("[data-open-dialog]");
    if (opener) {
      var dialog = document.getElementById(opener.getAttribute("data-open-dialog"));
      if (dialog && dialog.showModal) dialog.showModal();
    }
    var closer = event.target.closest("[data-close-dialog]");
    if (closer) {
      var openDialog = closer.closest("dialog");
      if (openDialog) openDialog.close();
    }
  });

  // ---- جداکننده هزارگان زنده در فیلدهای مبلغ ----
  document.querySelectorAll(".amount-input").forEach(function (input) {
    input.addEventListener("input", function () {
      var caretFromEnd = input.value.length - input.selectionStart;
      input.value = groupThousands(input.value);
      var pos = Math.max(0, input.value.length - caretFromEnd);
      try { input.setSelectionRange(pos, pos); } catch (e) { /* بی‌اهمیت */ }
      recalcTotal();
    });
    input.addEventListener("blur", function () {
      input.value = groupThousands(input.value);
    });
  });

  // ---- ارقام فارسی در تاریخ ----
  document.querySelectorAll(".date-input").forEach(function (input) {
    input.addEventListener("blur", function () {
      var text = toLatinDigits(input.value).replace(/[.\-]/g, "/").trim();
      var m = text.match(/^(\d{4})\/(\d{1,2})\/(\d{1,2})$/);
      if (m) {
        text = m[1] + "/" + ("0" + m[2]).slice(-2) + "/" + ("0" + m[3]).slice(-2);
      }
      input.value = toPersianDigits(text);
    });
  });

  // ---- محاسبه خودکار مبلغ کل در فرم معامله ----
  var qtyInput = document.getElementById("id_quantity");
  var priceInput = document.getElementById("id_unit_price");
  var totalBox = document.getElementById("totalPreview");

  function recalcTotal() {
    if (!qtyInput || !priceInput || !totalBox) return;
    var qty = parseNumber(qtyInput.value);
    var price = parseNumber(priceInput.value);
    if (qty === null || price === null || qty <= 0 || price <= 0) {
      totalBox.textContent = "—";
      return;
    }
    var total = qty * price;
    totalBox.textContent = toPersianDigits(groupThousands(total.toFixed(0)));
  }

  if (qtyInput && priceInput) {
    [qtyInput, priceInput].forEach(function (el) {
      el.addEventListener("input", recalcTotal);
      el.addEventListener("change", recalcTotal);
    });
    recalcTotal();
  }

  // ---- نمایش مانده طرف حساب کنار فرم ثبت معامله ----
  var partySelect = document.getElementById("id_counterparty") || document.getElementById("id_party");
  var partyPanel = document.getElementById("partyBalance");

  function loadPartyBalance() {
    if (!partySelect || !partyPanel) return;
    var id = partySelect.value;
    if (!id) {
      partyPanel.innerHTML = '<p class="muted">طرف حساب را انتخاب کنید تا مانده فعلی‌اش نشان داده شود.</p>';
      return;
    }
    partyPanel.innerHTML = '<p class="muted">در حال خواندن مانده…</p>';
    fetch("/api/party/" + id + "/balance/", { headers: { "X-Requested-With": "fetch" } })
      .then(function (r) {
        if (!r.ok) throw new Error("failed");
        return r.json();
      })
      .then(function (data) {
        if (!data.rows.length) {
          partyPanel.innerHTML = '<p class="muted">این طرف حساب هیچ مانده‌ای ندارد.</p>';
          return;
        }
        var html = "";
        data.rows.forEach(function (row) {
          var cls = row.negative ? "credit" : "debit";
          html += '<div class="row"><span>' + row.currency + "</span>" +
            '<span class="amount ' + cls + '">' + row.amount +
            " <em>" + row.state + "</em></span></div>";
        });
        html += '<div class="row"><span>ارزش کل به ' + data.unit + "</span>" +
          '<strong class="num">' + data.total_base + "</strong></div>";
        partyPanel.innerHTML = html;
      })
      .catch(function () {
        partyPanel.innerHTML = '<p class="muted">خواندن مانده ممکن نشد.</p>';
      });
  }

  if (partySelect && partyPanel) {
    partySelect.addEventListener("change", loadPartyBalance);
    loadPartyBalance();
  }

  // ---- پیشنهاد شرح: با کلیک، متن در کادر شرح می‌نشیند ----
  var descBox = document.getElementById("id_description");
  var descChips = document.getElementById("descSuggestions");
  if (descBox && descChips) {
    descChips.addEventListener("click", function (event) {
      var chip = event.target.closest(".chip-btn");
      if (!chip) return;
      descBox.value = chip.getAttribute("data-text") || "";
      descBox.focus();
    });
  }

  // ---- موجودی ارزها در نوار بالا، در همه صفحات ----
  var topbarBalances = document.getElementById("topbarBalances");

  function refreshTopbar() {
    if (!topbarBalances || document.hidden) return;
    fetch("/api/topbar-balances/", { headers: { "X-Requested-With": "fetch" } })
      .then(function (r) { return r.ok ? r.json() : Promise.reject(); })
      .then(function (data) {
        if (!data.rows || !data.rows.length) return;
        var html = "";
        data.rows.forEach(function (row) {
          html += '<span class="tb-item"><span class="tb-name">' + row.name +
            '</span><span class="tb-value ' + row.sign + '">' +
            toPersianDigits(row.value) + "</span></span>";
        });
        topbarBalances.innerHTML = html;
      })
      .catch(function () { /* اتصال موقتاً قطع است؛ عددهای قبلی می‌مانند */ });
  }

  if (topbarBalances) {
    refreshTopbar();
    setInterval(refreshTopbar, 30000);
  }

  // ---- به‌روزرسانی زنده داشبورد بدون رفرش صفحه ----
  var liveHouse = document.getElementById("liveHouse");
  var liveRates = document.getElementById("liveRates");

  function refreshDashboard() {
    if (!liveHouse && !liveRates) return;
    if (document.hidden) return;
    fetch("/dashboard/data/", { headers: { "X-Requested-With": "fetch" } })
      .then(function (r) { return r.ok ? r.json() : Promise.reject(); })
      .then(function (data) {
        if (liveHouse && data.house) {
          var rows = "";
          data.house.forEach(function (item) {
            rows += "<tr><td>" + item.party + "</td><td>" + item.currency +
              '</td><td class="num"><span class="amount ' +
              (item.negative ? "credit" : "debit") + '">' + item.amount + "</span></td></tr>";
          });
          var body = liveHouse.querySelector("tbody");
          if (body && rows) body.innerHTML = rows;
        }
        if (liveRates && data.rates) {
          var rrows = "";
          data.rates.forEach(function (item) {
            rrows += "<tr><td>" + item.currency + '</td><td class="num">' +
              (item.rate || "—") + '</td><td class="muted">' + (item.at || "—") + "</td></tr>";
          });
          var rbody = liveRates.querySelector("tbody");
          if (rbody && rrows) rbody.innerHTML = rrows;
        }
      })
      .catch(function () { /* اتصال موقتاً قطع است؛ دفعه بعد دوباره تلاش می‌شود */ });
  }

  if (liveHouse || liveRates) {
    setInterval(refreshDashboard, 20000);
  }

  // ---- جلوگیری از ارسال دوباره فرم با دابل‌کلیک ----
  document.querySelectorAll("form[data-once]").forEach(function (form) {
    form.addEventListener("submit", function () {
      var btn = form.querySelector('button[type="submit"]');
      if (btn) {
        btn.disabled = true;
        btn.textContent = "در حال ثبت…";
        setTimeout(function () { btn.disabled = false; }, 8000);
      }
    });
  });
})();
