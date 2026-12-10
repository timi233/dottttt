// Pure memory-only adapter for the phone status shell. No requests, storage or DOM.
//
// The trusted transport associates each JSON-decoded response with its route
// operation and HTTP status. A caller must render getView() after every call,
// including begin() or disconnect() (offline/pagehide/session invalidation).
// Only one same-session refresh may complete; an old response cannot revive it.
const CLOSED = Object.freeze({connection: "disconnected", task: null});
const EMPTY = Object.freeze({connection: "ready", task: null});
const MAX_ROWS = 64;
const MAX_FILES = 32;
const states = new Set(["collecting", "queued", "running", "complete", "failed"]);
const outcomes = new Set(["complete", "failed"]);
const modes = new Set(["offline", "local-model"]);
const fileStates = new Set(["ready", "failed"]);
const own = Object.hasOwn;
const id = value => typeof value === "string" && value.length === 32 && /^[0-9a-f]+$/.test(value);
const integer = (value, min, max) => Number.isInteger(value) && value >= min && value <= max;

function shape(value, required, optional = []) {
  if (value === null || typeof value !== "object" || Object.getPrototypeOf(value) !== Object.prototype)
    return false;
  const allowed = new Set([...required, ...optional]);
  return required.every(key => own(value, key)) &&
    Reflect.ownKeys(value).every(key => allowed.has(key) &&
      own(Object.getOwnPropertyDescriptor(value, key), "value"));
}

function rows(value, max, matches, key) {
  if (!Array.isArray(value) || value.length > max) return false;
  const seen = new Set();
  for (const entry of value) {
    if (!matches(entry) || seen.has(entry[key])) return false;
    seen.add(entry[key]);
  }
  return true;
}

function body(reply, operation) {
  return shape(reply, ["status", "operation", "body"]) && reply.status === 200 &&
    reply.operation === operation ? reply.body : null;
}

function dashboard(value) {
  return shape(value, ["threads", "alerts"]) &&
    rows(value.threads, MAX_ROWS, item => shape(item, ["id"]) && id(item.id), "id") &&
    rows(value.alerts, MAX_ROWS, item => shape(item, ["task_id", "outcome", "state"]) &&
      id(item.task_id) && item.state === "unread" && outcomes.has(item.outcome), "task_id");
}

function task(value, details = false) {
  const optional = details ? ["expected", "files", "result"] : ["expected"];
  if (!shape(value, ["batch_id", "state", "ready"], optional) ||
      !id(value.batch_id) || !states.has(value.state) || !integer(value.ready, 0, MAX_FILES) ||
      (own(value, "expected") && (!integer(value.expected, 1, MAX_FILES) || value.ready > value.expected)))
    return false;
  if (own(value, "result") && (value.state !== "complete" ||
      !shape(value.result, ["mode"]) || !modes.has(value.result.mode))) return false;
  return !own(value, "files") || rows(value.files, MAX_FILES,
    file => shape(file, ["index", "status"]) && integer(file.index, 0, MAX_FILES - 1) &&
      fileStates.has(file.status), "index");
}

function checkedView(snapshot, selected) {
  if (!shape(snapshot, ["dashboard", "tasks", "detail"]) ||
      !dashboard(body(snapshot.dashboard, "dashboard_projected"))) return CLOSED;
  const listed = body(snapshot.tasks, "tasks_projected");
  if (!shape(listed, ["tasks"]) ||
      !rows(listed.tasks, MAX_ROWS, row => task(row), "batch_id")) return CLOSED;
  // Do not elect a task from random ID ordering or a notification. The caller
  // supplies the exact user-selected ID; an expired grant cannot preserve it.
  if (selected === null) return snapshot.detail === null ? EMPTY : CLOSED;
  if (!listed.tasks.some(entry => entry.batch_id === selected)) return CLOSED;
  const detail = body(snapshot.detail, "task_projected");
  if (!task(detail, true) || detail.batch_id !== selected) return CLOSED;
  // Only display safe status, never IDs, filenames, source slots, or text.
  return Object.freeze({connection: "ready", task: Object.freeze({
    state: detail.state, received: detail.ready, expected: detail.expected ?? null,
  })});
}

export function createMobileStatusViewAdapter() {
  let ticket = null;
  let selected = null;
  let view = CLOSED;
  function disconnect() {
    ticket = selected = null;
    view = CLOSED;
  }
  return Object.freeze({
    getView: () => view,
    begin(taskId = null) {
      disconnect();
      if (taskId !== null && !id(taskId)) return null;
      selected = taskId;
      ticket = Object.freeze({});
      return ticket;
    },
    commit(candidate, snapshot) {
      if (ticket === null || candidate !== ticket) return view;
      ticket = null;
      try {
        view = checkedView(snapshot, selected);
      } catch {
        view = CLOSED; // Any exceptional transport conversion fails closed.
      } finally {
        selected = null;
      }
      return view;
    },
    disconnect,
  });
}
