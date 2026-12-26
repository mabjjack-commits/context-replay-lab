"use strict";
(() => {
  const byId = id => document.getElementById(id);
  const metric = byId("metric");
  const outcome = byId("outcome");
  const query = byId("query");
  const expand = byId("expand");
  const probes = Array.from(document.querySelectorAll(".probe"), node => {
    const evidence = node.querySelectorAll(".evidence");
    const cells = Array.from(node.querySelectorAll(".cell"), (cell, i) => ({
      cell,
      ids: Array.from(evidence[i].querySelectorAll("code"), el => el.textContent.toLowerCase())
    }));
    return {node, cells, name: node.querySelector(".name").textContent.toLowerCase()};
  });

  function updateButton() {
    const visible = probes.filter(p => !p.node.hidden);
    expand.disabled = !visible.length;
    expand.textContent = visible.length && visible.every(p => p.node.open)
      ? "Collapse visible" : "Expand visible";
  }

  function apply() {
    const term = query.value.trim().toLowerCase();
    const state = outcome.value;
    const active = Boolean(metric.value || state || term);
    let rows = 0;
    let results = 0;
    for (const {node, cells, name} of probes) {
      let matched = false;
      for (const {cell, ids} of cells) {
        const change = cell.classList.contains("regression") || cell.classList.contains("changed");
        const match = (!metric.value || metric.value === cell.dataset.key)
          && (!state || state === cell.dataset.state
              || (state === "changed" && change)
              || (["regression", "missing", "blocked"].includes(state) && cell.classList.contains(state)))
          && (!term || name.includes(term) || ids.some(id => id.includes(term)));
        cell.classList.toggle("match", active && match);
        if (match) {
          matched = true;
          results++;
        }
      }
      node.hidden = !matched;
      if (matched) rows++;
    }
    byId("info").textContent = rows + " of " + probes.length + " probes · " + results
      + (active ? " matching results" : " metric results");
    byId("empty").hidden = rows !== 0;
    document.querySelector(".matrix").hidden = !rows;
    updateButton();
  }

  metric.addEventListener("change", apply);
  outcome.addEventListener("change", apply);
  query.addEventListener("input", apply);
  byId("reset").addEventListener("click", () => {
    metric.value = outcome.value = query.value = "";
    apply();
    metric.focus();
  });
  expand.addEventListener("click", () => {
    const open = probes.some(p => !p.node.hidden && !p.node.open);
    for (const p of probes) if (!p.node.hidden) p.node.open = open;
    updateButton();
  });
  let pending = false;
  document.addEventListener("toggle", () => {
    if (pending) return;
    pending = true;
    requestAnimationFrame(() => { pending = false; updateButton(); });
  }, true);
  apply();
  byId("filters").hidden = false;
})();
