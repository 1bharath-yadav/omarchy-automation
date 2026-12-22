.pragma library

function sanitizeId(rawId, fallbackPrefix, nextSerial) {
  var s = String(rawId || "").replace(/[^A-Za-z0-9._-]+/g, "_").replace(/^\.+/, "").slice(0, 64)
  if (s.length > 0) return s
  return (fallbackPrefix || "req") + "-" + String(Date.now()) + "-" + String(nextSerial)
}

function sanitizeLine(raw, maxLen) {
  var s = String(raw === undefined || raw === null ? "" : raw)
    .replace(/[\r\n\t\x00-\x1f\x7f]+/g, " ")
    .replace(/\s+/g, " ")
    .trim()
  if (s.length > maxLen) return s.slice(0, maxLen - 1) + "…"
  return s
}

function parseDetails(raw) {
  var items = []
  if (Array.isArray(raw)) items = raw
  else if (typeof raw === "string" && raw.length > 0) items = raw.split(/\r?\n/)
  var out = []
  for (var i = 0; i < items.length && out.length < 4; i++) {
    var line = sanitizeLine(items[i], 200)
    if (line.length > 0) out.push(line)
  }
  return out
}

function parseSteps(raw) {
  if (!Array.isArray(raw)) return []
  var out = []
  for (var i = 0; i < raw.length && out.length < 5; i++) {
    var item = raw[i]
    if (typeof item === "string") {
      var lbl = sanitizeLine(item, 120)
      if (lbl !== "") out.push({ label: lbl, status: "pending" })
    } else if (item && typeof item === "object") {
      var st = String(item.status || "pending").toLowerCase()
      if (st !== "done" && st !== "active" && st !== "pending" && st !== "error") st = "pending"
      var text = sanitizeLine(item.label !== undefined ? item.label : item.title, 120)
      if (text !== "") out.push({ label: text, status: st })
    }
  }
  return out
}

function parseOptions(raw) {
  if (!Array.isArray(raw)) return []
  var out = []
  for (var i = 0; i < raw.length && out.length < 4; i++) {
    var item = raw[i]
    if (typeof item === "string") {
      var lbl = sanitizeLine(item, 100)
      if (lbl !== "") out.push({ id: String(i + 1), label: lbl, hint: "" })
    } else if (item && typeof item === "object") {
      var oid = sanitizeId(item.id !== undefined ? item.id : String(i + 1), "opt", i + 1)
      var label = sanitizeLine(item.label !== undefined ? item.label : item.title, 100)
      var hint = sanitizeLine(item.hint, 48)
      if (label !== "") out.push({ id: oid, label: label, hint: hint })
    }
  }
  return out
}

function upsertTaskList(tasks, payload, nowMs) {
  var id = sanitizeLine(payload.id, 48)
  if (id === "") return tasks
  var ttl = Number(payload.ttlMs !== undefined ? payload.ttlMs : 600000)
  if (!isFinite(ttl) || ttl <= 0) ttl = 600000
  var st = sanitizeLine(payload.state || "working", 24).toLowerCase()
  var nextTask = {
    id: id,
    source: sanitizeLine(payload.source || "task", 24),
    title: sanitizeLine(payload.title || id, 64),
    state: st,
    statusText: sanitizeLine(payload.statusText || st, 32),
    waitingPrompt: Boolean(payload.waitingPrompt),
    expiresAt: nowMs + Math.max(1000, Math.min(3600000, ttl))
  }
  var out = []
  var replaced = false
  for (var i = 0; i < tasks.length; i++) {
    var cur = tasks[i]
    if (cur.expiresAt <= nowMs) continue
    if (cur.id === id) {
      out.push(nextTask)
      replaced = true
    } else {
      out.push(cur)
    }
  }
  if (!replaced) out.push(nextTask)
  if (out.length > 8) out = out.slice(out.length - 8)
  return out
}

function pruneTasks(tasks, nowMs) {
  var out = []
  for (var i = 0; i < tasks.length; i++) {
    if (tasks[i].expiresAt > nowMs) out.push(tasks[i])
  }
  return out
}
