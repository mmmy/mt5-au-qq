"use strict";

(() => {
  const dialog = document.getElementById("strategyIssuesDialog");
  const closeButton = document.getElementById("closeStrategyIssuesButton");
  const queryView = document.getElementById("strategyIssueQueryView");
  const filters = document.getElementById("strategyIssueFilters");
  const filterCategory = document.getElementById("strategyIssueFilterCategory");
  const filterPrice = document.getElementById("strategyIssueFilterPrice");
  const filterStart = document.getElementById("strategyIssueFilterStart");
  const filterEnd = document.getElementById("strategyIssueFilterEnd");
  const queryStatus = document.getElementById("strategyIssueQueryStatus");
  const table = document.getElementById("strategyIssueTable");
  const rows = document.getElementById("strategyIssueRows");
  const newButton = document.getElementById("newStrategyIssueButton");
  const form = document.getElementById("strategyIssueForm");
  const fields = document.getElementById("strategyIssueFields");
  const category = document.getElementById("strategyIssueCategory");
  const alertSelect = document.getElementById("strategyIssueAlert");
  const price = document.getElementById("strategyIssuePrice");
  const occurredAt = document.getElementById("strategyIssueOccurredAt");
  const description = document.getElementById("strategyIssueDescription");
  const saveButton = document.getElementById("saveStrategyIssue");
  const saveError = document.getElementById("strategyIssueSaveError");
  const optionsStatus = document.getElementById("strategyIssueOptionsStatus");
  const retryOptions = document.getElementById("retryStrategyIssueOptions");
  let alertOptions = [];
  let allPrices = [];
  let optionsRequest = 0;
  let queryRequest = 0;
  let saving = false;
  let pendingSave = null;

  document.getElementById("strategyIssueTimeZone").textContent = browserTimeZone;
  filterCategory.append(...[...category.options].slice(1).map(option => option.cloneNode(true)));

  function replaceOptions(select, options, placeholder) {
    const previous = select.value;
    select.replaceChildren(new Option(placeholder, ""), ...options);
    if (options.some(option => option.value === previous)) select.value = previous;
  }

  function updatePriceChoices() {
    const alert = alertOptions.find(option => String(option.alert_id) === alertSelect.value);
    const prices = alert?.prices ?? allPrices;
    replaceOptions(price, prices.map(value => new Option(value, value)), "请选择水平价");
    price.disabled = !prices.length;
    saveButton.disabled = !prices.length;
  }

  async function loadOptions(alertId) {
    const request = ++optionsRequest;
    optionsStatus.textContent = "正在读取警报价位……";
    retryOptions.hidden = true;
    try {
      const options = await apiRequest("/api/strategy-issues/alert-options");
      if (request !== optionsRequest || !dialog.open) return;
      alertOptions = options;
      allPrices = [...new Set(options.flatMap(alert => alert.prices))].sort((a, b) => Number(a) - Number(b));
      const choices = options.map(alert => new Option(
        `#${alert.alert_id} · ${formatDate(alert.create_time)}`, String(alert.alert_id),
      ));
      replaceOptions(alertSelect, choices, "全部警报的价位");
      replaceOptions(filterPrice, allPrices.map(value => new Option(value, value)), "全部水平价");
      const selectedAlert = choices.find(option => option.value === String(alertId));
      if (selectedAlert) alertSelect.value = selectedAlert.value;
      alertSelect.disabled = !options.length;
      filterPrice.disabled = !allPrices.length;
      updatePriceChoices();
      optionsStatus.textContent = !allPrices.length ? "暂无已保存的警报价位。"
        : alertId && !selectedAlert ? "这条警报没有可选价位，请重新选择关联警报。" : "";
    } catch (error) {
      if (request !== optionsRequest || !dialog.open) return;
      optionsStatus.textContent = `读取警报价位失败。${error.message}`;
      retryOptions.hidden = false;
    }
  }

  function renderIssues(issues, saved) {
    const content = document.createDocumentFragment();
    const headings = table.querySelector("table");
    for (const issue of issues) {
      const row = document.createElement("tr");
      appendCell(row, issue.category);
      appendCell(row, issue.price);
      const time = appendCell(row, formatDate(issue.occurred_at));
      const recorded = document.createElement("small");
      recorded.className = "strategy-issue-recorded";
      recorded.textContent = `记录于 ${formatDate(issue.created_at)}`;
      time.append(recorded);
      appendCell(row, issue.alert_id ? `#${issue.alert_id}` : "—");
      appendCell(row, issue.description, "strategy-issue-note");
      labelTableRow(row, headings);
      content.append(row);
    }
    rows.replaceChildren(content);
    table.hidden = !issues.length;
    const result = issues.length ? `共 ${issues.length} 条记录` : "没有符合条件的问题记录。";
    queryStatus.textContent = saved ? `记录已保存。${result}` : result;
  }

  async function loadIssues({ saved = false } = {}) {
    const request = ++queryRequest;
    table.hidden = true;
    queryStatus.textContent = "正在读取问题记录……";
    try {
      const start = filterStart.value;
      const end = filterEnd.value;
      if (start && end && start > end) throw new Error("开始日期不能晚于结束日期。");
      const params = new URLSearchParams();
      if (filterCategory.value) params.set("category", filterCategory.value);
      if (filterPrice.value) params.set("price", filterPrice.value);
      if (start) params.set("occurred_from", new Date(`${start}T00:00`).toISOString());
      if (end) params.set("occurred_before", new Date(`${shiftISODate(end, 1)}T00:00`).toISOString());
      const issues = await apiRequest(`/api/strategy-issues?${params}`);
      if (request === queryRequest && dialog.open) renderIssues(issues, saved);
    } catch (error) {
      if (request !== queryRequest || !dialog.open) return;
      queryStatus.textContent = `${saved ? "记录已保存。" : ""}${error.message}`;
    }
  }

  function showForm(open) {
    form.hidden = !open;
    queryView.hidden = open;
    (open ? category : newButton).focus();
  }

  function openDialog(alertId = null) {
    if (dialog.open) return;
    queryRequest++;
    pendingSave = null;
    form.reset();
    filters.reset();
    table.hidden = true;
    queryStatus.textContent = "";
    saveError.hidden = true;
    alertOptions = [];
    allPrices = [];
    alertSelect.disabled = true;
    filterPrice.disabled = true;
    replaceOptions(alertSelect, [], "全部警报的价位");
    replaceOptions(filterPrice, [], "全部水平价");
    updatePriceChoices();
    retryOptions.onclick = () => loadOptions(alertId);
    dialog.showModal();
    showForm(alertId !== null);
    loadOptions(alertId);
    if (alertId === null) loadIssues();
  }

  function selectedOccurrence() {
    const time = new Date(occurredAt.value);
    if (Number.isNaN(time.getTime())) return null;
    const clock = [time.getHours(), time.getMinutes()].map(value => String(value).padStart(2, "0")).join(":");
    return `${isoDate(time)}T${clock}` === occurredAt.value.slice(0, 16) ? time.toISOString() : null;
  }

  async function saveIssue(event) {
    event.preventDefault();
    if (saving || !form.reportValidity()) return;
    const time = selectedOccurrence();
    const note = description.value.trim();
    if (!note || !time) {
      saveError.textContent = note ? "请选择有效的发生时间。" : "请填写问题说明。";
      saveError.hidden = false;
      (note ? occurredAt : description).focus();
      return;
    }
    const payload = {
      category: category.value, price: price.value, occurred_at: time, description: note,
      alert_id: alertSelect.value ? Number(alertSelect.value) : null,
    };
    const key = JSON.stringify(payload);
    if (pendingSave?.key !== key) pendingSave = { key, requestId: createRequestId() };
    saving = true;
    fields.disabled = true;
    closeButton.disabled = true;
    saveError.hidden = true;
    saveButton.textContent = "保存中……";
    try {
      await apiRequest("/api/strategy-issues", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ ...payload, request_id: pendingSave.requestId }),
      });
      pendingSave = null;
      form.reset();
      filters.reset();
      updatePriceChoices();
      showForm(false);
      loadIssues({ saved: true });
    } catch (error) {
      saveError.textContent = error.message;
      saveError.hidden = false;
    } finally {
      saving = false;
      fields.disabled = false;
      closeButton.disabled = false;
      saveButton.textContent = "保存记录";
    }
  }

  document.getElementById("openStrategyIssuesButton").addEventListener("click", () => openDialog());
  closeButton.addEventListener("click", () => dialog.close());
  dialog.addEventListener("cancel", event => { if (saving) event.preventDefault(); });
  dialog.addEventListener("click", event => { if (event.target === dialog && !saving) dialog.close(); });
  filters.addEventListener("submit", event => { event.preventDefault(); loadIssues(); });
  form.addEventListener("submit", saveIssue);
  alertSelect.addEventListener("change", updatePriceChoices);
  newButton.addEventListener("click", () => showForm(true));
  document.getElementById("backToStrategyIssueQuery").addEventListener("click", () => {
    showForm(false);
    loadIssues();
  });
  window.StrategyIssues = { openForAlert: openDialog };
})();
