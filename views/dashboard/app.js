/* Human-like Memory 面板逻辑：记忆 / 人物 / 关系 */
(function () {
  "use strict";

  var PREFIX = "/page";
  var api = null;
  var tab = "memories";
  var mem = { page: 1, size: 30, status: "", type: "", emotion: "", q: "", low: "", order: "time" };
  var ppl = { page: 1, size: 40, status: "", q: "" };
  var selected = {};        // 勾选的 atom id
  var pageAtomIds = [];     // 当前页的 id 列表（导出当前页用）
  var lastDeleted = null;   // {id, prev} 软删后撤销用
  var emoNames = {};        // code -> 中文

  function $(id) { return document.getElementById(id); }
  function esc(s) {
    return String(s == null ? "" : s)
      .replace(/&/g, "&amp;").replace(/</g, "&lt;")
      .replace(/>/g, "&gt;").replace(/"/g, "&quot;");
  }

  function waitBridge(timeoutMs) {
    return new Promise(function (resolve) {
      var deadline = Date.now() + (timeoutMs || 8000);
      (function poll() {
        if (window.AstrBotPluginView || window.AstrBotPluginPage) return resolve(true);
        if (Date.now() > deadline) return resolve(false);
        setTimeout(poll, 80);
      })();
    });
  }

  async function call(path, params) {
    if (!api || !api.apiGet) throw new Error("桥接不可用");
    return await api.apiGet(PREFIX + path, params || {});
  }

  async function post(path, body) {
    if (!api || !api.apiPost) throw new Error("桥接不支持 POST");
    var d = await api.apiPost(PREFIX + path, body || {});
    if (d && d.status && d.status !== "ok") throw new Error(d.message || "请求失败");
    return d;
  }

  /* ================= 人物卡 ================= */
  async function loadPersonCards() {
    var box = $("personCards");
    if (!box) return;
    box.innerHTML = '<div class="empty">加载中…</div>';
    try {
      var d = await call("/persons");
      var items = d.items || [];
      var cnt = $("cntPC");
      if (cnt) cnt.textContent = items.length;
      if (!items.length) {
        box.innerHTML = '<div class="empty">还没有人物卡</div>';
        return;
      }
      box.innerHTML = items.map(function (it) {
        var aliases = (it.aliases || []).map(function (a) {
          return '<span class="alias-chip" data-key="' + esc(it.key) + '" data-alias="' + esc(a.text) + '">' +
            esc(a.text) + '<em>' + esc(a.kind || "") + '</em><b class="alias-x" title="删掉这个叫法">×</b></span>';
        }).join("");
        var habits = it.habits || {};
        var h = Object.keys(habits).map(function (k) {
          return '<div class="row"><div class="k">' + esc(k) + '</div><div class="v">' + esc(habits[k]) + '</div></div>';
        }).join("");
        return '<div class="person-card">' +
          '<div class="person-top"><b>' + esc(it.name) + '</b>' +
          (it.relation ? '<span class="tag">' + esc(it.relation) + '</span>' : '') +
          '<span class="muted">' + esc(it.updated_text || "") + '</span>' +
          '<button class="ghost tiny pc-del" data-key="' + esc(it.key) + '">删</button></div>' +
          '<div class="alias-row">' + (aliases || '<span class="muted small">还没有别称</span>') + '</div>' +
          (h ? '<div class="person-habits">' + h + '</div>' : '') +
          (it.notes ? '<div class="muted small">' + esc(it.notes) + '</div>' : '') +
          '</div>';
      }).join("");
      each(box.querySelectorAll(".alias-x"), function (x) {
        x.addEventListener("click", async function (e) {
          e.stopPropagation();
          var chip = x.parentNode;
          try {
            await post("/person/alias", {
              person_key: chip.dataset.key, alias: chip.dataset.alias, action: "remove"
            });
            loadPersonCards();
          } catch (err) { hint("删除别称失败：" + err.message, true); }
        });
      });
      each(box.querySelectorAll(".pc-del"), function (b) {
        b.addEventListener("click", async function () {
          if (b.dataset.armed !== "1") { b.dataset.armed = "1"; b.textContent = "确认？"; return; }
          try { await post("/person/delete", { person_key: b.dataset.key }); loadPersonCards(); }
          catch (err) { hint("删除失败：" + err.message, true); }
        });
      });
    } catch (e) {
      box.innerHTML = '<div class="empty">加载失败：' + esc(e.message) + '</div>';
    }
  }

  async function savePersonCard() {
    var name = ($("pcName").value || "").trim();
    if (!name) { hint("先填名字", true); return; }
    var aliases = ($("pcAlias").value || "")
      .split(/[,，、\s]+/).filter(Boolean)
      .map(function (t) { return { text: t, kind: "外号" }; });
    var habits = ($("pcHabits").value || "").trim();
    try {
      await post("/person/update", {
        person_key: name, name: name, aliases: aliases,
        relation: ($("pcRelation").value || "").trim(), habits: habits
      });
      $("pcAlias").value = "";
      hint("已保存：" + name);
      loadPersonCards();
    } catch (e) { hint("保存失败：" + e.message, true); }
  }

  /* ================= 知识库 ================= */
  var kb = { page: 1, size: 20, kind: "", total: 0 };

  async function loadKnowledge() {
    var box = $("kbList");
    if (!box) return;
    box.innerHTML = '<div class="empty">加载中…</div>';
    try {
      var d = await call("/knowledge", { limit: kb.size, offset: (kb.page - 1) * kb.size, kind: kb.kind });
      var items = d.items || [];
      kb.total = d.total || 0;
      var cnt = $("cntKB");
      if (cnt) cnt.textContent = kb.total;
      if (!items.length) {
        box.innerHTML = '<div class="empty">还没有知识</div>';
        $("kbPager").innerHTML = "";
        return;
      }
      var label = { subject: "学科", person: "某人", skill: "技能", common: "常识" };
      box.innerHTML = items.map(function (it) {
        return '<div class="kb-card">' +
          '<div class="kb-top"><span class="tag kind-' + esc(it.category) + '">' +
          esc(label[it.category] || it.category) + '</span>' +
          (it.subject ? '<span class="tag">' + esc(it.subject) + '</span>' : '') +
          '<span class="muted">出现 ' + (it.mention_count || 0) + ' 次 · 把握 ' +
          Math.round((it.confidence || 0) * 100) + '% · ' + esc(it.created_text || "") + '</span>' +
          '<button class="ghost tiny kb-del" data-id="' + it.id + '">删</button></div>' +
          '<div class="kb-text">' + esc(it.content) + '</div>' +
          '</div>';
      }).join("");
      each(box.querySelectorAll(".kb-del"), function (b) {
        b.addEventListener("click", async function () {
          if (b.dataset.armed !== "1") { b.dataset.armed = "1"; b.textContent = "确认？"; return; }
          try { await post("/knowledge/delete", { id: parseInt(b.dataset.id, 10) }); loadKnowledge(); }
          catch (err) { hint("删除失败：" + err.message, true); }
        });
      });
      var pages = Math.max(1, Math.ceil(kb.total / kb.size));
      $("kbPager").innerHTML =
        '<button class="ghost" data-p="' + Math.max(1, kb.page - 1) + '"' + (kb.page <= 1 ? " disabled" : "") + '>上一页</button>' +
        '<span class="muted">' + kb.page + " / " + pages + "（共 " + kb.total + " 条）</span>" +
        '<button class="ghost" data-p="' + Math.min(pages, kb.page + 1) + '"' + (kb.page >= pages ? " disabled" : "") + '>下一页</button>';
      each($("kbPager").querySelectorAll("button"), function (b) {
        b.addEventListener("click", function () { kb.page = parseInt(b.dataset.p, 10) || 1; loadKnowledge(); });
      });
    } catch (e) {
      box.innerHTML = '<div class="empty">加载失败：' + esc(e.message) + '</div>';
    }
  }

  /* ================= 我不知道 ================= */
  async function loadUnknowns() {
    var box = $("unknownList");
    if (!box) return;
    box.innerHTML = '<div class="empty">加载中…</div>';
    try {
      var d = await call("/unknowns", { limit: 100 });
      var items = d.items || [];
      var cnt = $("cntUnk");
      if (cnt) cnt.textContent = d.total || 0;
      if (!items.length) {
        box.innerHTML = '<div class="empty">暂时没有答不上来的事</div>';
        return;
      }
      box.innerHTML = items.map(function (it) {
        return '<div class="kb-card">' +
          '<div class="kb-top"><span class="tag">被问 ' + (it.asked_count || 0) + ' 次</span>' +
          '<span class="muted">' + esc(it.last_text || "") + '</span>' +
          '<button class="ghost tiny unk-learn" data-topic="' + esc(it.topic) + '">已学会</button>' +
          '<button class="ghost tiny unk-del" data-topic="' + esc(it.topic) + '">删</button></div>' +
          '<div class="kb-text">' + esc(it.topic) + '</div>' +
          (it.note ? '<div class="muted small">' + esc(it.note) + '</div>' : '') +
          '</div>';
      }).join("");
      each(box.querySelectorAll(".unk-learn"), function (b) {
        b.addEventListener("click", async function () {
          try {
            await post("/unknown/resolve", { topic: b.dataset.topic });
            loadUnknowns();
          } catch (err) { hint("标记失败：" + err.message, true); }
        });
      });
      each(box.querySelectorAll(".unk-del"), function (b) {
        b.addEventListener("click", async function () {
          if (b.dataset.armed !== "1") { b.dataset.armed = "1"; b.textContent = "确认？"; return; }
          try {
            await post("/unknown/delete", { topic: b.dataset.topic });
            loadUnknowns();
          } catch (err) { hint("删除失败：" + err.message, true); }
        });
      });
    } catch (e) {
      box.innerHTML = '<div class="empty">加载失败：' + esc(e.message) + '</div>';
    }
  }

  function bindExtra() {
    var ur = $("unkRefresh");
    if (ur) ur.addEventListener("click", loadUnknowns);
    var s = $("pcSave");
    if (s) s.addEventListener("click", savePersonCard);
    var kr = $("kbRefresh");
    if (kr) kr.addEventListener("click", loadKnowledge);
    var kk = $("kbKind");
    if (kk) kk.addEventListener("change", function () { kb.kind = this.value; kb.page = 1; loadKnowledge(); });
  }

  /* ================= 统计 ================= */
  async function loadStats() {
    try {
      var d = await call("/stats");
      var st = d.by_status_cn || {};
      var cards = [
        ["记忆", d.memories, ""],
        ["事件原子", d.atoms_total, ""],
        ["暂存", st["暂存"] || 0, "等定性"],
        ["正式", st["正式"] || 0, "在用"],
        ["待定", st["待定"] || 0, "最底层"],
        ["遗忘库", st["遗忘库"] || 0, "提起才回"],
        ["平均重要性", d.avg_importance, ""]
      ];
      $("stats").innerHTML = cards.map(function (c) {
        return '<div class="stat"><div class="k">' + c[0] + '</div><div class="v">' + c[1] +
          (c[2] ? '<small>' + c[2] + '</small>' : '') + '</div></div>';
      }).join("");
      $("badge").textContent = d.semantic ? "语义 开" : "关键词";
      $("cntMem").textContent = d.atoms_total || 0;
      renderEmoChips(d.by_emotion_raw || {});
    } catch (e) {
      $("stats").innerHTML = '<div class="stat"><div class="k">统计失败</div><div class="v" style="font-size:12px">' +
        esc(e.message) + '</div></div>';
    }
  }

  function renderEmoChips(raw) {
    var box = $("emoChips");
    if (!box) return;
    var keys = Object.keys(raw || {}).filter(function (k) { return k && k !== "neutral"; });
    keys.sort(function (a, b) { return raw[b] - raw[a]; });
    if (!keys.length) { box.innerHTML = ""; return; }
    box.innerHTML =
      '<span class="emo-chip-label">点一下按情绪筛：</span>' +
      keys.slice(0, 14).map(function (k) {
        return '<button class="emo-chip" data-code="' + esc(k) + '">' +
          esc(emoNames[k] || k) + " <b>" + raw[k] + "</b></button>";
      }).join("");
    each(box.querySelectorAll(".emo-chip"), function (el) {
      el.addEventListener("click", function () {
        mem.emotion = el.dataset.code;
        mem.page = 1;
        if ($("fEmotion")) $("fEmotion").value = mem.emotion;
        switchTab("memories");
        loadMemories();
      });
    });
  }

  /* ================= 记忆 ================= */
  async function loadMemories() {
    var list = $("list");
    list.innerHTML = '<div class="empty">加载中…</div>';
    try {
      var d = await call("/atoms", {
        page: mem.page, size: mem.size, status: mem.status,
        type: mem.type, emotion: mem.emotion, q: mem.q, low: mem.low, order: mem.order
      });
      var items = d.items || [];
      pageAtomIds = items.map(function (a) { return a.id; });
      if (!items.length) {
        list.innerHTML = '<div class="empty">没有符合条件的记忆</div>';
        $("pager").innerHTML = "";
        $("footHint").textContent = "共 0 条";
        return;
      }
      list.innerHTML = items.map(memCard).join("");
      each(list.querySelectorAll(".card"), function (el) {
        el.addEventListener("click", function () { showAtom(el.dataset.id); });
      });
      each(list.querySelectorAll(".pick"), function (cb) {
        cb.checked = !!selected[cb.dataset.id];
        cb.addEventListener("click", function (e) { e.stopPropagation(); });
        cb.addEventListener("change", function () {
          if (this.checked) selected[this.dataset.id] = true;
          else delete selected[this.dataset.id];
          updateBatchBar();
        });
      });
      renderPager($("pager"), d.page, d.pages, function (p) { mem.page = p; loadMemories(); });
      $("footHint").textContent = "共 " + d.total + " 条";
    } catch (e) {
      list.innerHTML = '<div class="empty">加载失败：' + esc(e.message) + "</div>";
    }
  }

  function highlight(text) {
    var s = esc(text);
    var q = String(mem.q || "").trim();
    if (!q) return s;
    try {
      var re = new RegExp("(" + esc(q).replace(/[.*+?^${}()|[\]\\]/g, "\\$&") + ")", "gi");
      return s.replace(re, "<mark>$1</mark>");
    } catch (e) {
      return s;
    }
  }

  function memCard(a) {
    var tags = [
      '<span class="tag">' + esc(a.status_cn) + "</span>",
      '<span class="tag">' + esc(a.type_cn) + (a.subtype_cn ? "·" + esc(a.subtype_cn) : "") + "</span>",
      '<span class="tag">' + esc(a.layer_cn) + "</span>"
    ];
    if (a.nature_cn) {
      tags.push('<span class="tag nature-' + esc(a.nature) + '">' + esc(a.nature_cn) + " " + a.nature_conf + "</span>");
    }
    if (a.emotion_cn && a.emotion !== "neutral") {
      var who = (a.emotion_meta && a.emotion_meta.who) || "";
      var whoCn = who === "me" ? "她" : who === "owner" ? "主人" : who && who !== "other" ? who : "";
      tags.push('<span class="tag emo">' + esc(a.emotion_cn) + (whoCn ? "·" + esc(whoCn) : "") + "</span>");
    }
    if (a.privacy === "sensitive") tags.push('<span class="tag privacy">私密</span>');
    if (a.who_name) tags.push('<span class="tag">' + esc(a.who_name) + "</span>");
    tags.push('<span class="tag">重要性 ' + a.importance + "</span>");
    tags.push('<span class="tag time">' + esc(a.create_text) + " · " + esc(a.age) + "</span>");
    return '<div class="card st-' + esc(a.status) + '" data-id="' + a.id + '">' +
      '<input type="checkbox" class="pick" data-id="' + a.id + '" title="选中做批量操作" />' +
      '<div class="content">' + highlight(a.content) + "</div>" +
      '<div class="meta">' + tags.join("") + "</div></div>";
  }

  function updateBatchBar() {
    var ids = Object.keys(selected);
    var bar = $("batchBar");
    if (!bar) return;
    bar.hidden = ids.length === 0;
    $("batchInfo").textContent = "已选 " + ids.length + " 条";
  }

  async function batchAction(action, status) {
    var ids = Object.keys(selected).map(function (x) { return parseInt(x, 10); });
    if (!ids.length) return;
    if (!api || !api.apiPost) { $("footHint").textContent = "桥接不支持 POST"; return; }
    try {
      var d = await api.apiPost(PREFIX + "/atom/batch", {
        ids: ids, action: action, status: status || "active"
      });
      $("footHint").textContent = "批量完成：" + ((d && d.done) || 0) + " 条";
      selected = {};
      updateBatchBar();
      loadMemories();
      loadStats();
      loadTodos();
    } catch (e) {
      $("footHint").textContent = "批量失败：" + e.message;
    }
  }

  async function loadTodos() {
    var box = $("todoBar");
    if (!box) return;
    try {
      var d = await call("/todos");
      var items = [
        ["calibrate", "待校准", d.calibrate],
        ["ask_owner", "待问主人", d.ask_owner],
        ["activations", "活化火花", d.activations],
        ["archived", "遗忘库", d.archived]
      ];
      box.innerHTML = items.map(function (it) {
        return '<button class="todo-chip" data-kind="' + it[0] + '">' +
          '<b>' + (it[2] || 0) + '</b> ' + it[1] + "</button>";
      }).join("");
      each(box.querySelectorAll(".todo-chip"), function (el) {
        el.addEventListener("click", function () {
          var kind = el.dataset.kind;
          if (kind === "activations") {
            switchTab("activations");
            return;
          }
          switchTab("memories");
          if (kind === "calibrate") {
            mem.low = "1"; mem.status = ""; if ($("fLow")) $("fLow").checked = true;
          } else if (kind === "ask_owner") {
            mem.low = ""; mem.status = ""; if ($("fLow")) $("fLow").checked = false;
          } else if (kind === "archived") {
            mem.low = ""; mem.status = "archived"; mem.order = "time";
          }
          mem.page = 1;
          loadMemories();
        });
      });
    } catch (e) {
      box.innerHTML = "";
    }
  }

  async function showAtom(id) {
    $("dTitle").textContent = "记忆 #" + id;
    $("dBody").innerHTML = '<div class="empty">加载中…</div>';
    $("mask").classList.add("show");
    try {
      var a = await call("/atom", { id: id });
      renderAtom(a);
    } catch (e) {
      $("dBody").innerHTML = '<div class="empty">加载失败：' + esc(e.message) + "</div>";
    }
  }

  function renderAtom(a) {
    var rows = [
      ["内容", a.content],
      ["状态", a.status_cn],
      ["谁对谁", a.layer_cn],
      ["类型", a.type_cn + (a.subtype_cn ? " / " + a.subtype_cn : "")],
      ["性质", (a.nature_cn || "未定性") + (a.nature ? "（" + a.nature_conf + "）" : "")],
      ["情绪", a.emotion_cn
        ? a.emotion_cn + "（" + a.emotion_conf + "）"
          + ((a.emotion_meta && a.emotion_meta.who) ? " · " + esc(a.emotion_meta.who) : "")
          + ((a.emotion_meta && a.emotion_meta.intensity != null) ? " · 强度 " + a.emotion_meta.intensity : "")
        : "-"],
      ["说话人", (a.who_name || "-") + (a.who_id ? " (" + a.who_id + ")" : "")],
      ["来源", a.source === "group" ? "群聊" : a.source === "private" ? "私聊" : "-"],
      ["隐私", a.privacy === "sensitive" ? "私密（不外带）" : "普通"],
      ["重要性", String(a.importance)],
      ["时间", a.create_text + "（" + a.age + "）"],
      ["分区", a.partition_key || "-"],
      ["所属记忆", "#" + a.memory_id]
    ];
    var html = rows.map(function (r) {
      return '<div class="row"><div class="k">' + r[0] + '</div><div class="v">' + esc(r[1]) + "</div></div>";
    }).join("");
    if (a.context && a.context.length) {
      html += '<div class="row"><div class="k">上文</div><div class="v">';
      a.context.forEach(function (c) {
        html += '<div class="quote"><b>' + esc(c.who || "?") + "：</b>" + esc(c.text || "") + "</div>";
      });
      html += "</div></div>";
    }
    // 这条记忆怎么来的
    var why = [];
    if (a.memory_summary) why.push(["那次对话", a.memory_summary]);
    if (a.memory_time) why.push(["总结时间", a.memory_time + (a.memory_is_group ? "（群聊）" : "（私聊）")]);
    if (a.session_id) why.push(["会话", a.session_id]);
    var rel = (a.metadata && a.metadata.relevance) || "";
    if (rel) {
      var relCn = { direct: "对她说的话", mention: "提到她", about: "关于她的事", unrelated: "和她无关" }[rel] || rel;
      why.push(["相关性", relCn]);
    }
    if (a.nature_reason) why.push(["判定依据", a.nature_reason]);
    if (why.length) {
      html += '<div class="why"><div class="why-title">这条记忆怎么来的</div>';
      why.forEach(function (w) {
        html += '<div class="row"><div class="k">' + w[0] + '</div><div class="v">' + esc(w[1]) + "</div></div>";
      });
      html += "</div>";
    }
    html += '<div class="act-bar">' +
      '<button class="primary" id="atomEdit">编辑</button>' +
      '<button class="ghost" id="atomRejudge">重新判</button>' +
      '<button class="ghost danger" id="atomDel">移入遗忘库</button>' +
      "</div>" +
      '<div class="op-hint" id="opHint"></div>';
    $("dBody").innerHTML = html;
    $("atomEdit").addEventListener("click", function () { renderAtomEdit(a); });
    $("atomRejudge").addEventListener("click", function () { rejudgeAtom(a.id, this); });
    $("atomDel").addEventListener("click", function () { renderAtomDeleteConfirm(a); });
  }

  async function rejudgeAtom(id, btn) {
    if (!api || !api.apiPost) { hint("桥接不支持 POST", true); return; }
    try {
      if (btn) { btn.disabled = true; btn.textContent = "判中…"; }
      var d = await api.apiPost(PREFIX + "/atom/reclassify", { atom_id: id });
      loadMemories();
      loadTodos();
      var fresh = await call("/atom", { id: id });
      renderAtom(fresh);
      hint("已重判：" + ((d && d.nature_cn) || "") + " / " + ((d && d.emotion_cn) || ""));
    } catch (e) {
      hint("重判失败：" + e.message, true);
      if (btn) { btn.disabled = false; btn.textContent = "重新判"; }
    }
  }

  function renderAtomDeleteConfirm(a) {
    var bar = $("dBody").querySelector(".act-bar");
    if (!bar) return;
    bar.className = "act-bar confirm-bar";
    bar.innerHTML =
      '<span class="confirm-text">把 #' + a.id + " 移入遗忘库？（可撤销）</span>" +
      '<button class="danger-solid" id="delYes">确认移入</button>' +
      '<button class="ghost" id="delNo">取消</button>';
    $("delYes").addEventListener("click", function () { deleteAtom(a.id, this, a.status); });
    $("delNo").addEventListener("click", function () { renderAtom(a); });
  }

  function hint(text, isErr) {
    var el = $("opHint");
    if (!el) return;
    el.textContent = text || "";
    el.className = "op-hint" + (isErr ? " err" : text ? " ok" : "");
  }

  function showUndo(id, prev) {
    var bar = $("dBody").querySelector(".act-bar");
    if (!bar) return;
    bar.className = "act-bar confirm-bar";
    bar.innerHTML =
      '<span class="confirm-text">#' + id + " 已移入遗忘库</span>" +
      '<button class="primary" id="undoBtn">撤销</button>' +
      '<button class="ghost" id="undoClose">关闭</button>';
    $("undoBtn").addEventListener("click", function () { undoDelete(id, prev, this); });
    $("undoClose").addEventListener("click", function () { $("mask").classList.remove("show"); });
  }

  async function undoDelete(id, prev, btn) {
    if (!api || !api.apiPost) return;
    try {
      if (btn) btn.disabled = true;
      await api.apiPost(PREFIX + "/atom/restore", { atom_id: id, status: prev || "active" });
      var fresh = await call("/atom", { id: id });
      renderAtom(fresh);
      hint("已撤销，恢复了");
      loadMemories();
      loadStats();
      loadTodos();
    } catch (e) {
      hint("撤销失败：" + e.message, true);
      if (btn) btn.disabled = false;
    }
  }

  function renderAtomEdit(a) {
    var statuses = [
      ["active", "生效"], ["candidate", "暂存"],
      ["dormant", "待定"], ["archived", "归档"]
    ];
    var opts = statuses.map(function (s) {
      return '<option value="' + s[0] + '"' + (a.status === s[0] ? " selected" : "") + ">" + s[1] + "</option>";
    }).join("");
    var html =
      '<div class="edit-form">' +
      '<label class="el">内容</label>' +
      '<textarea id="eContent" rows="5">' + esc(a.content) + "</textarea>" +
      '<label class="el">重要性（0-1）</label>' +
      '<input id="eImp" type="number" step="0.05" min="0" max="1" value="' + a.importance + '">' +
      '<label class="el">说话人</label>' +
      '<input id="eWho" type="text" value="' + esc(a.who_name || "") + '">' +
      '<label class="el">状态</label>' +
      '<select id="eStatus">' + opts + "</select>" +
      '<div class="act-bar"><button class="primary" id="atomSave">保存</button>' +
      '<button class="ghost" id="atomCancel">取消</button></div>' +
      "</div>";
    $("dBody").innerHTML = html;
    $("atomCancel").addEventListener("click", function () { renderAtom(a); });
    $("atomSave").addEventListener("click", function () { saveAtom(a); });
  }

  async function saveAtom(a) {
    if (!api || !api.apiPost) { hint("桥接不支持 POST", true); return; }
    var body = {
      atom_id: a.id,
      content: $("eContent").value,
      importance: parseFloat($("eImp").value),
      who_name: $("eWho").value,
      status: $("eStatus").value
    };
    try {
      $("atomSave").disabled = true;
      await api.apiPost(PREFIX + "/atom/update", body);
      loadMemories();
      loadStats();
      var fresh = await call("/atom", { id: a.id });
      renderAtom(fresh);
      hint("已保存");
      $("dBody").scrollTop = 0;
    } catch (e) {
      hint("保存失败：" + e.message, true);
      $("atomSave").disabled = false;
    }
  }

  async function deleteAtom(id, btn, prevStatus) {
    if (!api || !api.apiPost) { hint("桥接不支持 POST", true); return; }
    try {
      if (btn) { btn.disabled = true; btn.textContent = "移入中…"; }
      await api.apiPost(PREFIX + "/atom/delete", { atom_id: id, soft: true });
      showUndo(id, prevStatus || "active");
      loadMemories();
      loadStats();
      loadTodos();
    } catch (e) {
      hint("操作失败：" + e.message, true);
      if (btn) { btn.disabled = false; btn.textContent = "确认移入"; }
    }
  }

  /* ================= 导出 ================= */

  var expContent = "";
  var expName = "";

  function openExport() {
    var scope = [];
    if (mem.status) scope.push("状态=" + $("fStatus").options[$("fStatus").selectedIndex].text);
    if (mem.type) scope.push("类型=" + $("fType").options[$("fType").selectedIndex].text);
    if (mem.emotion) scope.push("情绪=" + ($("fEmotion") ? $("fEmotion").options[$("fEmotion").selectedIndex].text : mem.emotion));
    if (mem.q) scope.push("关键词=" + mem.q);
    $("expScope").textContent = scope.length
      ? "范围：" + scope.join(" · ")
      : "范围：全部记忆（当前未筛选）";
    $("expText").value = "";
    expContent = "";
    $("expHint").textContent = "";
    $("expMask").classList.add("show");
  }

  async function genExport() {
    var fmt = $("expFormat").value;
    var scope = ($("expScopeSel") && $("expScopeSel").value) || "filtered";
    var params = {
      format: fmt, status: mem.status, type: mem.type,
      emotion: mem.emotion, q: mem.q, limit: 2000
    };
    if (scope === "page") {
      params.limit = mem.size;
      params.offset = (mem.page - 1) * mem.size;
    } else if (scope === "picked") {
      var ids = Object.keys(selected);
      if (!ids.length) { $("expHint").textContent = "还没勾选任何记忆"; return; }
      params.ids = ids.join(",");
      params.limit = ids.length;
    }
    $("expHint").textContent = "生成中…";
    try {
      var d = await call("/export", params);
      expContent = d.content || "";
      expName = d.filename || "记忆导出.txt";
      $("expText").value = expContent;
      $("expHint").textContent = "已生成 " + (d.count || 0) + " 条";
    } catch (e) {
      $("expHint").textContent = "生成失败：" + e.message;
    }
  }

  function copyExport() {
    if (!expContent) { $("expHint").textContent = "先点「生成」"; return; }
    var ta = $("expText");
    try {
      ta.removeAttribute("readonly");
      ta.select();
      var ok = document.execCommand && document.execCommand("copy");
      ta.setAttribute("readonly", "readonly");
      if (ok) { $("expHint").textContent = "已复制到剪贴板"; return; }
    } catch (e) {}
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(expContent).then(
        function () { $("expHint").textContent = "已复制到剪贴板"; },
        function () { $("expHint").textContent = "复制被拦，请手动全选复制"; }
      );
    } else {
      $("expHint").textContent = "复制被拦，请手动全选复制";
    }
  }

  function dlExport() {
    if (!expContent) { $("expHint").textContent = "先点「生成」"; return; }
    try {
      var type = expName.endsWith(".json") ? "application/json"
        : expName.endsWith(".csv") ? "text/csv" : "text/markdown";
      var blob = new Blob([expContent], { type: type + ";charset=utf-8" });
      var url = URL.createObjectURL(blob);
      var a = document.createElement("a");
      a.href = url;
      a.download = expName;
      document.body.appendChild(a);
      a.click();
      setTimeout(function () {
        document.body.removeChild(a);
        URL.revokeObjectURL(url);
      }, 1000);
      $("expHint").textContent = "已开始下载（若被拦，用「复制」）";
    } catch (e) {
      $("expHint").textContent = "下载失败，用「复制」吧";
    }
  }

  /* ================= 人物 ================= */
  async function loadPeople() {
    var box = $("peopleList");
    box.innerHTML = '<div class="empty">加载中…</div>';
    try {
      var d = await call("/people", {
        page: ppl.page, size: ppl.size, status: ppl.status, q: ppl.q
      });
      var items = d.items || [];
      $("cntPpl").textContent = d.total || 0;
      if (!items.length) {
        box.innerHTML = '<div class="empty">还没有认过人</div>';
        return;
      }
      box.innerHTML = items.map(function (p) {
        var pills = [];
        if (p.rel_count > 0) {
          pills.push('<span class="pill rel">' + p.rel_count + " 条关系</span>");
        } else {
          pills.push('<span class="pill lonely">孤立</span>');
        }
        if (p.is_unknown) pills.push('<span class="pill">待认</span>');
        if (p.status !== "active") pills.push('<span class="pill">' + esc(p.status) + "</span>");
        return '<div class="pcard' + (p.is_unknown ? " unk" : "") + '" data-id="' + esc(p.person_id) + '">' +
          '<div class="name">' + esc(p.names) + "</div>" +
          '<div class="sub">提及 ' + p.mention_count + " 次 · 重要 " + p.importance +
          "<br>最近 " + esc(p.last_seen_text) + "</div>" +
          (p.tone ? '<div class="tone">「' + esc(p.tone) + "」</div>" : "") +
          '<div class="rel">' + pills.join("") + "</div></div>";
      }).join("");
      each(box.querySelectorAll(".pcard"), function (el) {
        el.addEventListener("click", function () { showPerson(el.dataset.id); });
      });
      renderPager($("ppager"), d.page, d.pages, function (p) { ppl.page = p; loadPeople(); });
    } catch (e) {
      box.innerHTML = '<div class="empty">加载失败：' + esc(e.message) + "</div>";
    }
  }

  async function showPerson(pid) {
    $("dTitle").textContent = "人物 " + pid;
    $("dBody").innerHTML = '<div class="empty">加载中…</div>';
    $("mask").classList.add("show");
    try {
      var c = await call("/person", { id: pid });
      var html = '';
      if (c.tone) {
        html += '<div class="row"><div class="k">我对他的感受</div><div class="v">' +
          '<b>' + esc(c.tone) + '</b></div></div>';
      }
      html += '<div class="row"><div class="k">身份</div><div class="v">' +
        (c.is_unknown ? "待认（还没确认是谁）" : "已认") + "</div></div>";
      html += '<div class="row"><div class="k">状态</div><div class="v">' +
        esc(c.status || "active") + " · 提及 " + (c.mention_count || 0) +
        " 次 · 重要 " + (c.importance || 0) + "</div></div>";
      if (c.tags && c.tags.length) {
        html += '<div class="row"><div class="k">叫法</div><div class="v">';
        c.tags.forEach(function (t) {
          html += '<div class="quote">' + esc(t.value) + " <span style='color:#8b97ab'>(" +
            esc(t.kind) + " · " + esc(t.source) + " · " + t.confidence + ")</span></div>";
        });
        html += "</div></div>";
      }
      if (c.relations && c.relations.length) {
        html += '<div class="row"><div class="k">关系</div><div class="v">';
        c.relations.forEach(function (r) {
          html += '<div class="quote">跟 <b>' + esc(r.other_name || r.other_id) + "</b> 是" +
            esc(r.rel_type) + " <span style='color:#8b97ab'>(" + esc(r.verified) +
            " " + r.confidence + ")</span></div>";
        });
        html += "</div></div>";
      } else {
        html += '<div class="row"><div class="k">关系</div><div class="v">还没有跟任何人建立关系（孤立原子，但依然在库里）</div></div>';
      }
      $("dBody").innerHTML = html;
    } catch (e) {
      $("dBody").innerHTML = '<div class="empty">加载失败：' + esc(e.message) + "</div>";
    }
  }

  /* ================= 数据质量 ================= */
  async function loadQuality() {
    var grid = $("qGrid");
    grid.innerHTML = '<div class="empty">加载中…</div>';
    try {
      var d = await call("/quality");
      function cell(label, value, warn) {
        var cls = warn ? "q-item warn" : "q-item";
        return '<div class="' + cls + '"><div class="q-k">' + label +
          '</div><div class="q-v">' + value + "</div></div>";
      }
      var cells = [
        cell("原子总数", d.atoms, false),
        cell("who_id 空", d.who_id_empty, d.who_id_empty > 50),
        cell("who_name 空", d.who_name_empty, d.who_name_empty > 50),
        cell("person_ids 空", d.person_ids_empty, d.person_ids_empty > 50),
        cell("判据空", d.nature_reason_empty, d.nature_reason_empty > 100),
        cell("低重要性(≤0.35)", d.importance_low, d.importance_low > 200),
        cell("expired", d.expired, d.expired > 0),
        cell("人物", d.people, false),
        cell("关系总数", d.relations, false),
        cell("我对别人", d.relations_me, false),
        cell("别人之间", d.relations_other, false),
        cell("有底色", d.tone_filled, false),
        cell("底色变更", d.tone_history, false),
        cell("关系证据", d.evidence, d.evidence === 0),
        cell("pending 脏数据", d.pending_junk, d.pending_junk > 0)
      ];
      grid.innerHTML = cells.join("");

      // 三个分布图（横条）
      function bars(el, rows, key, label) {
        var max = 0;
        rows.forEach(function (r) { if (r.n > max) max = r.n; });
        el.innerHTML = rows.map(function (r) {
          var pct = max ? Math.round(r.n * 100 / max) : 0;
          return '<div class="q-bar-row"><span class="q-bar-k">' +
            esc(r[key]) + '</span><span class="q-bar"><i style="width:' +
            pct + '%"></i></span><span class="q-bar-n">' + r.n + "</span></div>";
        }).join("") || '<div class="empty">没数据</div>';
      }
      bars($("qImportance"), d.importance_dist || [], "imp", "重要性");
      bars($("qNature"), d.nature_dist || [], "nature", "性质");
      bars($("qMtype"), d.mtype_dist || [], "mtype", "类型");
    } catch (e) {
      grid.innerHTML = '<div class="empty">加载失败：' + esc(e.message) + "</div>";
    }
  }

  /* ================= 关系 + 图谱 ================= */
  var graphData = { nodes: [], edges: [] };

  async function loadRelations() {
    var box = $("relList");
    box.innerHTML = '<div class="empty">加载中…</div>';
    try {
      var g = await call("/graph");
      graphData = { nodes: g.nodes || [], edges: g.edges || [] };
      $("cntRel").textContent = graphData.edges.length;
      drawGraph();
      var d = await call("/relations", { limit: 200 });
      var items = d.items || [];
      if (!items.length) {
        box.innerHTML = '<div class="empty">还没有记过关系。跟她说「小明是我朋友」试试</div>';
        return;
      }
      box.innerHTML = items.map(function (r) {
        var guess = r.source === "inferred" ? '<span class="guess">（猜的）</span>' : "";
        return '<div class="rel-row">' +
          '<div class="rel-main"><span class="pair">' + esc(r.a_name) + "</span>" +
          '<span class="type">—' + esc(r.rel_type) + "—</span>" +
          '<span class="pair">' + esc(r.b_name) + "</span>" + guess +
          '<span class="conf">' + esc(r.verified) + " " + r.confidence +
          " · " + esc(r.from_text) + "</span></div>" +
          (r.tone ? '<div class="rel-tone">「' + esc(r.tone) + "」</div>" : "") +
          "</div>";
      }).join("");
    } catch (e) {
      box.innerHTML = '<div class="empty">加载失败：' + esc(e.message) + "</div>";
    }
  }

  /* 极简力导向：节点少，够看 */
  var layout = { nodes: [], anim: 0 };

  function prepareLayout() {
    var W = 1100, H = 520;
    var n = graphData.nodes.length;
    var pos = {};
    graphData.nodes.forEach(function (node, i) {
      var ang = (i / Math.max(1, n)) * Math.PI * 2;
      var r = Math.min(W, H) * 0.34;
      pos[node.id] = {
        x: W / 2 + Math.cos(ang) * r * (0.6 + 0.4 * Math.random()),
        y: H / 2 + Math.sin(ang) * r * (0.6 + 0.4 * Math.random()),
        vx: 0, vy: 0, node: node
      };
    });
    layout.nodes = Object.keys(pos).map(function (k) { return pos[k]; });
    layout.pos = pos;
    layout.W = W; layout.H = H;
  }

  function stepLayout() {
    var nodes = layout.nodes;
    var W = layout.W, H = layout.H;
    // 斥力
    for (var i = 0; i < nodes.length; i++) {
      for (var j = i + 1; j < nodes.length; j++) {
        var a = nodes[i], b = nodes[j];
        var dx = a.x - b.x, dy = a.y - b.y;
        var d2 = dx * dx + dy * dy + 1;
        var f = 6000 / d2;
        var d = Math.sqrt(d2);
        a.vx += (dx / d) * f; a.vy += (dy / d) * f;
        b.vx -= (dx / d) * f; b.vy -= (dy / d) * f;
      }
    }
    // 边拉力
    graphData.edges.forEach(function (e) {
      var a = layout.pos[e.a], b = layout.pos[e.b];
      if (!a || !b) return;
      var dx = b.x - a.x, dy = b.y - a.y;
      var d = Math.sqrt(dx * dx + dy * dy) + 1;
      var f = (d - 150) * 0.012;
      a.vx += (dx / d) * f; a.vy += (dy / d) * f;
      b.vx -= (dx / d) * f; b.vy -= (dy / d) * f;
    });
    // 向心 + 阻尼
    nodes.forEach(function (n) {
      n.vx += (W / 2 - n.x) * 0.002;
      n.vy += (H / 2 - n.y) * 0.002;
      n.vx *= 0.85; n.vy *= 0.85;
      n.x = Math.max(40, Math.min(W - 40, n.x + n.vx));
      n.y = Math.max(36, Math.min(H - 36, n.y + n.vy));
    });
  }

  function drawGraph() {
    var cv = $("graph");
    if (!cv || !graphData.nodes.length) {
      if (cv) {
        var c0 = cv.getContext("2d");
        c0.clearRect(0, 0, cv.width, cv.height);
        $("graphHint").textContent = "还没有人，聊几句再来";
      }
      return;
    }
    prepareLayout();
    for (var k = 0; k < 220; k++) stepLayout();
    renderGraph();
    $("graphHint").textContent =
      graphData.nodes.length + " 个人 · " + graphData.edges.length + " 条关系（灰色是没有关系的人）";
  }

  function renderGraph() {
    var cv = $("graph");
    var dpr = window.devicePixelRatio || 1;
    var cssW = cv.clientWidth || 1100;
    var cssH = 520;
    cv.width = cssW * dpr;
    cv.height = cssH * dpr;
    cv.style.height = cssH + "px";
    var ctx = cv.getContext("2d");
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, cssW, cssH);

    var sx = cssW / layout.W, sy = cssH / layout.H;

    // 边
    graphData.edges.forEach(function (e) {
      var a = layout.pos[e.a], b = layout.pos[e.b];
      if (!a || !b) return;
      ctx.beginPath();
      ctx.moveTo(a.x * sx, a.y * sy);
      ctx.lineTo(b.x * sx, b.y * sy);
      var c = e.confidence || 0.5;
      ctx.strokeStyle = e.source === "inferred"
        ? "rgba(251,191,36," + (0.25 + c * 0.5) + ")"
        : "rgba(91,192,255," + (0.2 + c * 0.6) + ")";
      ctx.lineWidth = 1 + c * 2;
      ctx.stroke();
    });

    // 节点
    layout.nodes.forEach(function (n) {
      var x = n.x * sx, y = n.y * sy;
      var node = n.node;
      var r = 5 + (node.importance || 0.3) * 10;
      ctx.beginPath();
      ctx.arc(x, y, r, 0, Math.PI * 2);
      ctx.fillStyle = node.unknown ? "#fbbf24"
        : node.status === "archived" ? "#6b7280" : "#5bc0ff";
      ctx.fill();
      ctx.fillStyle = "#c8d2e0";
      ctx.font = "12px sans-serif";
      ctx.textAlign = "center";
      ctx.fillText(node.name || "", x, y - r - 5);
    });
  }

  /* ================= 火花（活化因子） ================= */
  var aKindFilter = "";
  async function loadActivations() {
    var box = $("actList");
    box.innerHTML = '<div class="empty">加载中…</div>';
    try {
      var d = await call("/activations");
      var all = d.items || [];
      $("cntAct").textContent = all.length;
      var items = all.filter(function (x) { return !aKindFilter || x.kind === aKindFilter; });
      if (!items.length) { box.innerHTML = '<div class="empty">还没有火花</div>'; return; }
      box.innerHTML = items.map(function (a) {
        return '<div class="card act-card">' +
          '<div class="content">' + esc(a.content) + '</div>' +
          '<div class="meta">' +
            '<span class="tag">' + (a.kind === "hot" ? "热" : "冷") + '</span>' +
            '<span class="tag">火花 ' + a.spark + '</span>' +
            '<span class="tag">命中 ' + a.hit_count + ' 次</span>' +
            '<span class="tag">重要性 ' + a.importance + '</span>' +
            (a.note ? '<span class="tag">' + esc(a.note) + '</span>' : '') +
            (a.last_hit_text !== "-" ? '<span class="tag time">上次 ' + esc(a.last_hit_text) + '</span>' : '') +
          '</div></div>';
      }).join("");
    } catch (e) {
      box.innerHTML = '<div class="empty">加载失败：' + esc(e.message) + '</div>';
    }
  }

  /* ================= 设置 ================= */
  var cfgData = null;
  async function loadSettings() {
    var grid = $("setGrid");
    grid.innerHTML = '<div class="empty">加载中…</div>';
    try {
      var d = await call("/config");
      var items = (d && d.items) || {};
      cfgData = items;
      var keys = Object.keys(items).sort();
      grid.innerHTML = keys.map(function (k) {
        var it = items[k];
        var id = "cfg_" + k;
        var label = '<span class="set-label">' + esc(it.label) +
          (it.hint ? '<small>' + esc(it.hint) + '</small>' : '') + '</span>';
        if (it.type === "bool") {
          return '<label class="set-item">' + label +
            '<input type="checkbox" id="' + id + '"' + (it.value ? " checked" : "") + '></label>';
        }
        if (it.type === "int" || it.type === "float") {
          return '<label class="set-item">' + label +
            '<input type="number" step="' + (it.type === "int" ? "1" : "any") +
            '" id="' + id + '" value="' + it.value + '"></label>';
        }
        return '<label class="set-item">' + label +
          '<input type="text" id="' + id + '" value="' + esc(String(it.value)) + '"></label>';
      }).join("");
    } catch (e) {
      grid.innerHTML = '<div class="empty">加载失败：' + esc(e.message) + '</div>';
    }
  }

  async function saveSettings() {
    if (!cfgData) return;
    var body = {};
    Object.keys(cfgData).forEach(function (k) {
      var el = $("cfg_" + k);
      if (!el) return;
      var it = cfgData[k];
      if (it.type === "bool") body[k] = el.checked;
      else if (it.type === "int") body[k] = parseInt(el.value, 10) || 0;
      else if (it.type === "float") body[k] = parseFloat(el.value) || 0;
      else body[k] = el.value;
    });
    $("saveHint").textContent = "保存中…";
    try {
      if (!api || !api.apiPost) throw new Error("桥接不支持 POST");
      await api.apiPost(PREFIX + "/config", body);
      $("saveHint").textContent = "已保存";
    } catch (e) {
      $("saveHint").textContent = "保存失败：" + e.message;
    }
  }

  /* ================= 通用 ================= */

  function each(list, fn) { Array.prototype.forEach.call(list, fn); }

  function renderPager(box, page, pages, onGo) {
    if (pages <= 1) { box.innerHTML = ""; return; }
    var html = "";
    var start = Math.max(1, page - 2), end = Math.min(pages, start + 4);
    if (start > 1) html += '<button data-p="1">1</button>';
    for (var i = start; i <= end; i++) {
      html += '<button data-p="' + i + '"' + (i === page ? ' class="on"' : "") + ">" + i + "</button>";
    }
    if (end < pages) html += '<button data-p="' + pages + '">' + pages + "</button>";
    box.innerHTML = html;
    each(box.querySelectorAll("button"), function (b) {
      b.addEventListener("click", function () {
        onGo(parseInt(b.dataset.p, 10) || 1);
        window.scrollTo({ top: 0, behavior: "smooth" });
      });
    });
  }

  function switchTab(name) {
    tab = name;
    each($("tabs").querySelectorAll("button"), function (b) {
      b.classList.toggle("on", b.dataset.tab === name);
    });
    $("view-memories").hidden = name !== "memories";
    $("view-people").hidden = name !== "people";
    $("view-relations").hidden = name !== "relations";
    var qv = $("view-quality");
    if (qv) qv.hidden = name !== "quality";
    var av = $("view-activations");
    if (av) av.hidden = name !== "activations";
    var sv = $("view-settings");
    if (sv) sv.hidden = name !== "settings";
    var pv = $("view-personcards");
    if (pv) pv.hidden = name !== "personcards";
    var kv2 = $("view-knowledge");
    if (kv2) kv2.hidden = name !== "knowledge";
    var uv = $("view-unknowns");
    if (uv) uv.hidden = name !== "unknowns";
    if (name === "memories") loadMemories();
    if (name === "people") loadPeople();
    if (name === "relations") loadRelations();
    if (name === "quality") loadQuality();
    if (name === "activations") loadActivations();
    if (name === "settings") loadSettings();
    if (name === "personcards") loadPersonCards();
    if (name === "knowledge") loadKnowledge();
    if (name === "unknowns") loadUnknowns();
  }

  function bind() {
    $("refreshBtn").addEventListener("click", function () {
      loadStats();
      switchTab(tab);
    });
    each($("tabs").querySelectorAll("button"), function (b) {
      b.addEventListener("click", function () { switchTab(b.dataset.tab); });
    });
    $("searchBtn").addEventListener("click", function () {
      mem.q = $("fQ").value.trim(); mem.page = 1; loadMemories();
    });
    $("fQ").addEventListener("keydown", function (e) { if (e.key === "Enter") $("searchBtn").click(); });
    $("fStatus").addEventListener("change", function () { mem.status = this.value; mem.page = 1; loadMemories(); });
    $("fType").addEventListener("change", function () { mem.type = this.value; mem.page = 1; loadMemories(); });
    var fE = $("fEmotion");
    if (fE) fE.addEventListener("change", function () { mem.emotion = this.value; mem.page = 1; loadMemories(); });
    var fL = $("fLow");
    if (fL) fL.addEventListener("change", function () { mem.low = this.checked ? "1" : ""; mem.page = 1; loadMemories(); });
    var fS = $("fSize");
    if (fS) fS.addEventListener("change", function () { mem.size = parseInt(this.value, 10) || 30; mem.page = 1; loadMemories(); });
    $("pSearchBtn").addEventListener("click", function () {
      ppl.q = $("pQ").value.trim(); ppl.page = 1; loadPeople();
    });
    $("pQ").addEventListener("keydown", function (e) { if (e.key === "Enter") $("pSearchBtn").click(); });
    $("pStatus").addEventListener("change", function () { ppl.status = this.value; ppl.page = 1; loadPeople(); });
    $("closeBtn").addEventListener("click", function () { $("mask").classList.remove("show"); });
    $("mask").addEventListener("click", function (e) { if (e.target === $("mask")) $("mask").classList.remove("show"); });
    var eB = $("exportBtn");
    if (eB) eB.addEventListener("click", openExport);
    var eC = $("expClose");
    if (eC) eC.addEventListener("click", function () { $("expMask").classList.remove("show"); });
    var eM = $("expMask");
    if (eM) eM.addEventListener("click", function (e) { if (e.target === $("expMask")) $("expMask").classList.remove("show"); });
    var eG = $("expGen");
    if (eG) eG.addEventListener("click", genExport);
    var eP = $("expCopy");
    if (eP) eP.addEventListener("click", copyExport);
    var eD = $("expDl");
    if (eD) eD.addEventListener("click", dlExport);
    var fO = $("fOrder");
    if (fO) fO.addEventListener("change", function () { mem.order = this.value; mem.page = 1; loadMemories(); });
    var bS = $("bStatus");
    if (bS) bS.addEventListener("click", function () { batchAction("status", $("bStatusSel").value); });
    var bD = $("bDelete");
    if (bD) bD.addEventListener("click", function () {
      if (!this.dataset.armed) {
        this.dataset.armed = "1";
        this.textContent = "确认移入？";
        return;
      }
      delete this.dataset.armed;
      this.textContent = "移入遗忘库";
      batchAction("delete");
    });
    var bE = $("bExport");
    if (bE) bE.addEventListener("click", function () {
      if ($("expScopeSel")) $("expScopeSel").value = "picked";
      openExport();
      $("expHint").textContent = Object.keys(selected).length ? "" : "还没勾选任何记忆";
    });
    var bC = $("bClear");
    if (bC) bC.addEventListener("click", function () { selected = {}; updateBatchBar(); loadMemories(); });
    var aK = $("aKind");
    if (aK) aK.addEventListener("change", function () { aKindFilter = this.value; loadActivations(); });
    var aR = $("aRefresh");
    if (aR) aR.addEventListener("click", function () { loadActivations(); });
    var sC = $("saveCfg");
    if (sC) sC.addEventListener("click", function () { saveSettings(); });
    window.addEventListener("resize", function () {
      if (tab === "relations" && graphData.nodes.length) renderGraph();
    });
  }

  async function boot() {
    var ok = await waitBridge(8000);
    api = window.AstrBotPluginView || window.AstrBotPluginPage || null;
    if (api && api.ready) { try { await api.ready(); } catch (e) {} }
    bind();
    bindExtra();
    if (!ok || !api) {
      $("stats").innerHTML = '<div class="stat" style="grid-column:1/-1"><div class="k">页面桥接没加载成功</div>' +
        '<div class="v" style="font-size:13px">确认 AstrBot 4.24.2+，并从「插件 → 视图」入口打开</div></div>';
      $("list").innerHTML = '<div class="empty">桥接不可用时读不到数据</div>';
      return;
    }
    await loadEmotionOptions();
    await loadStats();
    loadTodos();
    await loadMemories();
    loadActivations();
  }

  async function loadEmotionOptions() {
    var sel = $("fEmotion");
    if (!sel) return;
    try {
      var d = await call("/emotions");
      var items = d.items || [];
      items.forEach(function (e) { emoNames[e.code] = e.name; });
      sel.innerHTML = '<option value="">全部情绪</option>' + items.map(function (e) {
        return '<option value="' + esc(e.code) + '">' + esc(e.name) + "</option>";
      }).join("");
    } catch (e) {
      /* 情绪库读不到就不显示筛选 */
    }
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", boot);
  } else {
    boot();
  }
})();
