"use strict";

(() => {
  const endpoint = "/api/strategy-issues";
  const dialog = document.getElementById("strategyIssuesDialog");
  const title = document.getElementById("strategyIssuesTitle");
  const closeButton = document.getElementById("closeStrategyIssuesButton");
  const queryView = document.getElementById("strategyIssueQueryView");
  const filters = document.getElementById("strategyIssueFilters");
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
  const resolved = document.getElementById("strategyIssueResolved");
  const description = document.getElementById("strategyIssueDescription");
  const causeInput = document.getElementById("strategyIssueCause");
  const queryButton = document.getElementById("showStrategyIssueQueryButton");
  const saveButton = document.getElementById("saveStrategyIssue");
  const saveError = document.getElementById("strategyIssueSaveError");
  const optionsStatus = document.getElementById("strategyIssueOptionsStatus");
  const retryOptions = document.getElementById("retryStrategyIssueOptions");
  let alertOptions = [];
  let optionsRequest = 0;
  let queryRequest = 0;
  let busy = false;
  let editingIssue = null;
  let pendingSave = null;
  const occurrenceFormatter = new Intl.DateTimeFormat("zh-CN", {
    timeZone: browserTimeZone, year: "numeric", month: "2-digit", day: "2-digit",
    hour: "2-digit", minute: "2-digit", hourCycle: "h23",
  });

  document.getElementById("strategyIssueTimeZone").textContent = browserTimeZone;

  function replaceOptions(select, options, placeholder) {
    const previous = select.value;
    select.replaceChildren(new Option(placeholder, ""), ...options);
    if (options.some(option => option.value === previous)) select.value = previous;
  }

  function updatePriceChoices() {
    const alert = alertOptions.find(option => String(option.alert_id) === alertSelect.value);
    const prices = alert?.prices ?? [];
    const placeholder = alert ? "请选择水平价" : "请先选择关联警报";
    replaceOptions(price, prices.map(value => new Option(value, value)), placeholder);
    price.disabled = !prices.length;
    saveButton.disabled = !prices.length;
  }

  function selectAlertPrice(alertId, priceValue) {
    if (alertId != null) {
      const value = String(alertId);
      alertSelect.value = [...alertSelect.options].some(option => option.value === value) ? value : "";
    }
    updatePriceChoices();
    if ([...price.options].some(option => option.value === priceValue)) price.value = priceValue;
  }

  async function loadOptions(alertId) {
    const request = ++optionsRequest;
    optionsStatus.textContent = "正在读取警报价位……";
    retryOptions.hidden = true;
    try {
      const options = await apiRequest(`${endpoint}/alert-options`);
      if (request !== optionsRequest || !dialog.open) return;
      alertOptions = options;
      const choices = options.map(alert => new Option(
        `#${alert.alert_id} · ${formatDate(alert.create_time)}`, String(alert.alert_id),
      ));
      replaceOptions(alertSelect, choices, "请选择关联警报");
      const selectedAlertId = editingIssue ? editingIssue.alert_id : alertId;
      alertSelect.disabled = !options.length;
      selectAlertPrice(selectedAlertId, editingIssue?.price);
      optionsStatus.textContent = !options.length ? "暂无已保存的警报价位。"
        : selectedAlertId && !alertSelect.value ? "这条警报没有可选价位，请重新选择关联警报。" : "";
    } catch (error) {
      if (request !== optionsRequest || !dialog.open) return;
      optionsStatus.textContent = `读取警报价位失败。${error.message}`;
      retryOptions.hidden = false;
    }
  }

  function issueActions(issue) {
    const actions = document.createElement("div");
    actions.className = "strategy-issue-row-actions";
    const editButton = document.createElement("button");
    editButton.type = "button";
    editButton.className = "button button-secondary";
    editButton.textContent = "修改";
    editButton.addEventListener("click", () => {
      resetForm(issue);
      showForm(true);
    });
    const deleteButton = document.createElement("button");
    deleteButton.type = "button";
    deleteButton.className = "button button-danger";
    deleteButton.textContent = "删除";
    deleteButton.addEventListener("click", () => deleteIssue(issue, deleteButton));
    actions.append(editButton, deleteButton);
    return actions;
  }

  function renderIssues(issues, notice) {
    const content = document.createDocumentFragment();
    const headings = table.querySelector("table");
    for (const issue of issues) {
      const row = document.createElement("tr");
      appendCell(row, issue.category ?? "未分类");
      appendCell(row, issue.price);
      appendCell(row, occurrenceFormatter.format(new Date(issue.occurred_at)));
      appendCell(row, issue.alert_id ? `#${issue.alert_id}` : "—");
      appendCell(row, issue.resolved ? "已解决" : "未解决", "strategy-issue-state");
      const note = appendCell(row, issue.description, "strategy-issue-note");
      if (issue.cause) {
        const cause = document.createElement("div");
        cause.className = "strategy-issue-cause";
        const label = document.createElement("strong");
        label.textContent = "问题原因";
        cause.append(label, issue.cause);
        note.append(cause);
      }
      appendCell(row, "").append(issueActions(issue));
      labelTableRow(row, headings);
      content.append(row);
    }
    rows.replaceChildren(content);
    table.hidden = !issues.length;
    const result = issues.length ? `共 ${issues.length} 条记录` : "没有符合条件的问题记录。";
    queryStatus.textContent = `${notice}${result}`;
  }

  async function loadIssues(notice = "") {
    const request = ++queryRequest;
    table.hidden = true;
    queryStatus.textContent = `${notice}正在读取问题记录……`;
    try {
      const params = new URLSearchParams();
      for (const [name, input] of [["occurred_from", filterStart], ["occurred_to", filterEnd]]) {
        if (!input.value) continue;
        const time = selectedOccurrence(input.value);
        if (!time) {
          input.focus();
          throw new Error("请选择有效的起止时间。");
        }
        params.set(name, time);
      }
      if (filterStart.value && filterEnd.value && params.get("occurred_from") > params.get("occurred_to")) {
        filterEnd.focus();
        throw new Error("结束时间不能早于开始时间。");
      }
      const issues = await apiRequest(`${endpoint}?${params}`);
      if (request === queryRequest && dialog.open) renderIssues(issues, notice);
    } catch (error) {
      if (request !== queryRequest || !dialog.open) return;
      queryStatus.textContent = `${notice}${error.message}`;
    }
  }

  function showForm(open) {
    form.hidden = !open;
    queryView.hidden = open;
    (open ? category : newButton).focus();
  }

  function resetForm(issue = null) {
    editingIssue = issue;
    pendingSave = null;
    category.querySelector("[data-retired-category]")?.remove();
    form.reset();
    saveError.hidden = true;
    title.textContent = issue ? "修改策略问题" : "策略问题";
    queryButton.textContent = issue ? "取消修改" : "返回列表";
    saveButton.textContent = issue ? "保存修改" : "保存记录";
    if (issue) {
      const issueCategory = issue.category ?? "";
      if (![...category.options].some(option => option.value === issueCategory)) {
        const retiredOption = new Option(`${issueCategory}（已停用）`, issueCategory);
        retiredOption.dataset.retiredCategory = "";
        category.add(retiredOption);
      }
      category.value = issueCategory;
      occurredAt.value = localOccurrence(new Date(issue.occurred_at));
      description.value = issue.description;
      causeInput.value = issue.cause ?? "";
      resolved.value = issue.resolved ? "true" : "false";
    }
    selectAlertPrice(issue?.alert_id, issue?.price);
  }

  function openDialog(alertId = null) {
    if (dialog.open) return;
    queryRequest++;
    filters.reset();
    table.hidden = true;
    queryStatus.textContent = "";
    alertOptions = [];
    alertSelect.disabled = true;
    replaceOptions(alertSelect, [], "请选择关联警报");
    resetForm();
    retryOptions.onclick = () => loadOptions(alertId);
    dialog.showModal();
    const fromAlert = alertId !== null;
    showForm(fromAlert);
    if (!fromAlert) loadIssues();
    loadOptions(alertId);
  }

  function localOccurrence(time) {
    const clock = [time.getHours(), time.getMinutes()].map(value => String(value).padStart(2, "0")).join(":");
    return `${isoDate(time)}T${clock}`;
  }

  function selectedOccurrence(value) {
    const time = new Date(value);
    if (Number.isNaN(time.getTime()) || time.getSeconds() || time.getMilliseconds()) return null;
    return localOccurrence(time) === value.slice(0, 16) ? time.toISOString() : null;
  }

  function showRecentIssues(days) {
    const today = isoDate(new Date());
    const firstDay = shiftISODate(today, 1 - days);
    filterStart.value = localOccurrence(new Date(`${firstDay}T00:00`));
    filterEnd.value = `${today}T23:59`;
    loadIssues();
  }

  function setBusy(value) {
    busy = value;
    fields.disabled = value;
    closeButton.disabled = value;
    filters.inert = value;
    table.inert = value;
  }

  async function saveIssue(event) {
    event.preventDefault();
    if (busy || price.disabled || !form.reportValidity()) return;
    const issue = editingIssue;
    const originalTime = issue?.occurred_at;
    const time = originalTime && localOccurrence(new Date(originalTime)) === occurredAt.value
      ? originalTime : selectedOccurrence(occurredAt.value);
    const note = description.value.trim();
    if (!note || !time) {
      saveError.textContent = note ? "请选择有效的发生时间。" : "请填写问题说明。";
      saveError.hidden = false;
      (note ? occurredAt : description).focus();
      return;
    }
    const payload = {
      category: category.value || null, price: price.value, occurred_at: time, description: note,
      cause: causeInput.value.trim(),
      alert_id: Number(alertSelect.value), resolved: resolved.value === "true",
    };
    if (!issue) {
      const key = JSON.stringify(payload);
      if (pendingSave?.key !== key) pendingSave = { key, requestId: createRequestId() };
      payload.request_id = pendingSave.requestId;
    }
    setBusy(true);
    saveError.hidden = true;
    saveButton.textContent = "保存中……";
    try {
      await apiRequest(issue ? `${endpoint}/${issue.id}` : endpoint, {
        method: issue ? "PUT" : "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
    } catch (error) {
      saveError.textContent = error.message;
      saveError.hidden = false;
      return;
    } finally {
      setBusy(false);
      saveButton.textContent = issue ? "保存修改" : "保存记录";
    }
    if (!issue) filters.reset();
    resetForm();
    showForm(false);
    loadIssues(issue ? "修改已保存。" : "记录已保存。");
  }

  async function deleteIssue(issue, button) {
    if (busy || !globalThis.confirm("确定删除这条策略问题记录吗？")) return;
    setBusy(true);
    button.textContent = "删除中……";
    queryStatus.textContent = "正在删除记录……";
    try {
      await apiRequest(`${endpoint}/${issue.id}`, { method: "DELETE" });
    } catch (error) {
      queryStatus.textContent = error.message;
      return;
    } finally {
      setBusy(false);
      button.textContent = "删除";
      button.focus();
    }
    newButton.focus();
    loadIssues("记录已删除。");
  }

  document.getElementById("openStrategyIssuesButton").addEventListener("click", () => openDialog());
  closeButton.addEventListener("click", () => dialog.close());
  dialog.addEventListener("cancel", event => { if (busy) event.preventDefault(); });
  dialog.addEventListener("click", event => { if (event.target === dialog && !busy) dialog.close(); });
  filters.addEventListener("submit", event => { event.preventDefault(); loadIssues(); });
  for (const button of filters.querySelectorAll("[data-strategy-issue-days]")) {
    button.addEventListener("click", () => showRecentIssues(Number(button.dataset.strategyIssueDays)));
  }
  document.getElementById("clearStrategyIssueRange").addEventListener("click", () => {
    filters.reset();
    loadIssues();
  });
  form.addEventListener("submit", saveIssue);
  alertSelect.addEventListener("change", updatePriceChoices);
  newButton.addEventListener("click", () => showForm(true));
  queryButton.addEventListener("click", () => {
    if (editingIssue) resetForm();
    showForm(false);
    loadIssues();
  });
  window.StrategyIssues = { openForAlert: openDialog };
})();
