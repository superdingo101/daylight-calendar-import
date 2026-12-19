import assert from "node:assert/strict";
import test from "node:test";

class FakeNode {
  constructor(tag) { this.tag = tag; this.children = []; this.attributes = {}; }
  append(...children) { this.children.push(...children); }
  replaceChildren(...children) { this.children = children; }
  setAttribute(name, value) { this.attributes[name] = value; }
  addEventListener(name, callback) { this[name] = callback; }
  focus() { this.focused = true; }
  querySelectorAll(selector) {
    const all = [this, ...this.children.flatMap(child => child.querySelectorAll(selector))];
    if (selector.startsWith("[")) {
      const [name, value] = selector.slice(1, -1).split("=");
      return all.filter(item => name in item.attributes && (value === undefined || item.attributes[name] === value));
    }
    return all.filter(item => item.tag === selector);
  }
  querySelector(selector) { return this.querySelectorAll(selector)[0] || null; }
  get elements() { return {namedItem: name => this.querySelectorAll("input").find(item => item.name === name)}; }
}
globalThis.document = {createElement: tag => new FakeNode(tag)};
const {HostedConnectionSettings, configureHostedService, loadHostedState, runHostedAction, trustedHostedOrigin, validateHostedState} = await import("./hosted_settings.js");
const snapshot = {
  entry_id: "entry-1", configured: true, automatic_lifecycle: false, api_origin: "https://api.example.test",
  account_origin: "https://account.example.test", account_url: null,
  state: "disconnected", credential_status: null, credential_expires_at: null,
};
const pairing = {user_code: "ABCD1234EFGH", verification_uri: "https://account.example.test/connect",
  expires_at: "2099-01-01T00:10:00Z", poll_interval_seconds: 5};
const texts = root => [root.textContent || "", ...root.children.flatMap(texts)];
const findButton = (root, text) => root.querySelectorAll("button").find(button => button.textContent === text);
const event = () => ({preventDefault() {}});
const flush = () => new Promise(resolve => setImmediate(resolve));

function setup(response = snapshot, options = {}) {
  const calls = [];
  let handler = async () => response;
  let hass = {user: {id: "owner", is_admin: true}, connection: {connected: true}, callWS: async message => {
    calls.push(message); return handler(message);
  }};
  const busy = [];
  const settings = new HostedConnectionSettings({getHass: () => hass, onBusy: value => busy.push(value), ...options});
  return {settings, calls, busy, setHass: value => { hass = value; }, getHass: () => hass,
    setHandler: value => { handler = value; }};
}

test("unconfigured service opens trusted origin fields without empty management controls", async () => {
  const missing = {...snapshot, configured: false, automatic_lifecycle: false,
    api_origin: null, account_origin: null, account_url: null, state: "not_configured"};
  const {settings} = setup(missing);
  await settings.load("entry-1");
  const details = settings.element.querySelectorAll("details");
  assert.equal(details.length, 2);
  assert.equal(details[0].open, true);
  assert.equal(details[1].open, true);
  assert.ok(settings.element.querySelector("[data-hosted-configure]"));
  assert.equal(texts(settings.element).includes("Manage connection"), false);
  assert.equal(settings.element.querySelector("[data-hosted-connect]"), null);
});

test("hosted client sends only explicit closed requests and never secrets", async () => {
  const calls = [];
  const hass = {callWS: async message => { calls.push(message); return snapshot; }};
  await loadHostedState(hass);
  await loadHostedState(hass, "entry-1");
  await configureHostedService(hass, "entry-1", snapshot.api_origin, snapshot.account_origin);
  await runHostedAction(hass, "entry-1", "connect", {processing_consent: true, installation_label: "Home", token: "secret"});
  await runHostedAction(hass, "entry-1", "disconnect", {confirm_disconnect: true, processing_consent: true, installation_label: "secret"});
  assert.deepEqual(calls, [
    {type: "daylight_calendar_import/hosted/get"},
    {type: "daylight_calendar_import/hosted/get", entry_id: "entry-1"},
    {type: "daylight_calendar_import/hosted/configure", entry_id: "entry-1", api_origin: snapshot.api_origin, account_origin: snapshot.account_origin},
    {type: "daylight_calendar_import/hosted/action", entry_id: "entry-1", action: "connect", processing_consent: true, installation_label: "Home"},
    {type: "daylight_calendar_import/hosted/action", entry_id: "entry-1", action: "disconnect", confirm_disconnect: true},
  ]);
  for (const input of [{processing_consent: false, installation_label: "Home"},
    {processing_consent: 1, installation_label: "Home"}, {processing_consent: true, installation_label: ""},
    {processing_consent: true, installation_label: "x".repeat(129)}]) {
    await assert.rejects(() => runHostedAction(hass, "entry-1", "connect", input), /consent/);
  }
  await assert.rejects(() => runHostedAction(hass, "entry-1", "clear_stop_marker"), /Unsupported/);
  await assert.rejects(() => configureHostedService(hass, "entry-1", "http://api.example.test", snapshot.account_origin), /HTTPS/);
  for (const input of [{}, {confirm_disconnect: false}, {confirm_disconnect: 1}]) {
    await assert.rejects(() => runHostedAction(hass, "entry-1", "disconnect", input), /Confirm local stop/);
  }
  assert.equal(calls.length, 5);
});

test("trusted origins canonicalize equivalent HTTPS destinations and reject URL tricks", () => {
  assert.equal(trustedHostedOrigin("https://API.example.test:443/"), snapshot.api_origin);
  assert.equal(trustedHostedOrigin("https://[2001:0db8::1]:8443"), "https://[2001:db8::1]:8443");
  for (const value of [null, 4, "http://api.example.test", "https://api.example.test/path", "https://u:p@api.example.test",
    "https://api.example.test?", "https://api.example.test#", "https://api.example.test\\evil", "https://api.example.test\n",
    "https://api.example.test:0", "https://" + "x".repeat(2041)]) assert.equal(trustedHostedOrigin(value), null);
});

test("hosted response is closed, entry-scoped, and secret-free", () => {
  assert.deepEqual(validateHostedState(snapshot, {entryId: "entry-1"}), snapshot);
  const unconfigured = {...snapshot, configured: false, automatic_lifecycle: false, api_origin: null, account_origin: null, state: "not_configured"};
  assert.deepEqual(validateHostedState(unconfigured), unconfigured);
  for (const value of [null, [], {}, {...snapshot, installation_token: "secret"}, {...snapshot, state: "<script>"},
    {...snapshot, configured: 1}, {...snapshot, entry_id: ""}, {...snapshot, credential_status: "secret"},
    {...snapshot, credential_expires_at: "2026-12-01T00:00:00"}, {...snapshot, configured: false},
    {...snapshot, api_origin: "http://api.example.test"}, {...snapshot, account_url: "https://foreign.example/account"},
    {...snapshot, account_url: "https://account.example.test/account?token=secret"}, {...snapshot, pairing}]) {
    assert.throws(() => validateHostedState(value), /Unexpected/);
  }
  assert.throws(() => validateHostedState(snapshot, {entryId: "other"}), /Unexpected/);
  assert.equal(validateHostedState({...snapshot, credential_expires_at: "2026-12-01T00:00:00+00:00",
    account_url: "https://account.example.test/account"}).account_url, "https://account.example.test/account");
});

test("pairing instructions can appear only on explicit connect and use the trusted account origin", async () => {
  const hass = {callWS: async () => ({...snapshot, pairing})};
  assert.deepEqual((await runHostedAction(hass, "entry-1", "connect", {processing_consent: true, installation_label: "Home"})).pairing, pairing);
  await assert.rejects(() => loadHostedState(hass), /Unexpected/);
  await assert.rejects(() => runHostedAction(hass, "entry-1", "poll"), /Unexpected/);
  for (const change of [{verification_uri: "javascript:alert(1)"}, {verification_uri: "https://other.example/connect"},
    {verification_uri: "https://owner:password@account.example.test/connect"}, {verification_uri: "https://account.example.test/connect?secret=x"},
    {verification_uri: "https://account.example.test/connect#secret"}, {verification_uri: "https://account.example.test/\nconnect"},
    {poll_interval_seconds: 4}, {poll_interval_seconds: 31}, {poll_interval_seconds: "5"}, {user_code: "<script>"},
    {expires_at: "invalid"}, {private_verifier: "secret"}]) {
    assert.throws(() => validateHostedState({...snapshot, pairing: {...pairing, ...change}}, {pairing: true}), /Unexpected/);
  }
});

test("connection UI needs explicit consent and disconnect confirmation, with no automatic polling", async () => {
  const {settings, calls, setHandler} = setup();
  await settings.load("entry-1");
  assert.equal(calls.length, 1);
  const form = settings.element.querySelector("[data-hosted-connect]");
  const consent = form.elements.namedItem("processing_consent");
  assert.equal(consent.checked, false);
  assert.equal(findButton(form, "Start new connection").disabled, true);
  form.submit(event()); await flush();
  assert.equal(calls.length, 1);
  setHandler(async message => message.action === "connect" ? {...snapshot, state: "pairing_pending", pairing} : snapshot);
  consent.checked = true; consent.change();
  assert.equal(findButton(form, "Start new connection").disabled, false);
  form.submit(event()); await flush();
  assert.equal(calls[1].action, "connect");
  assert.ok(texts(settings.element).includes("Approval code: ABCD1234EFGH"));
  assert.equal(settings.snapshot.pairing, undefined);
  const approve = settings.element.querySelectorAll("a").find(anchor => anchor.textContent === "Approve this connection");
  assert.equal(approve.href, pairing.verification_uri);
  assert.equal(approve.rel, "noopener noreferrer");
  assert.equal(calls.length, 2);
  const disconnect = settings.element.querySelector("[data-hosted-disconnect]");
  findButton(disconnect, "Disconnect").click();
  assert.equal(calls.length, 2);
  assert.equal(settings.confirmation.kind, "disconnect");
  findButton(settings.element, "Confirm disconnect").click(); await flush();
  assert.equal(calls[2].action, "disconnect");
  assert.equal(calls[2].confirm_disconnect, true);
  assert.equal(settings.pairing, null);
});

test("configuration and actions share admission and sanitize uncertain failures", async () => {
  const {settings, calls, busy, setHandler} = setup();
  await settings.load("entry-1");
  let finish;
  setHandler(() => new Promise(resolve => { finish = resolve; }));
  const action = settings.submit("reconcile");
  await settings.submit("disconnect");
  assert.equal(calls.length, 2);
  assert.equal(settings.busy, true);
  finish({...snapshot, state: "connected", credential_status: "current"}); await action;
  assert.deepEqual(busy, [true, false]);
  assert.equal(findButton(settings.element, "Renew credentials"), undefined);
  setHandler(async () => { throw new Error("secret token and verifier"); });
  await settings.submit("rotate");
  assert.equal(texts(settings.element).some(text => /secret token/.test(text)), false);
  assert.equal(texts(settings.element).some(text => /could not be confirmed/.test(text)), true);
  const config = settings.element.querySelector("[data-hosted-configure]");
  config.elements.namedItem("api_origin").value = "https://api2.example.test";
  config.submit(event()); await flush();
  assert.equal(calls.at(-1).type, "daylight_calendar_import/hosted/configure");
  assert.equal(settings.pairing, null);
});

test("owner repair and overlap retain only safe explicit actions and verified account links", async () => {
  const {settings, setHandler} = setup({...snapshot, state: "repair_required", credential_status: "overlap",
    credential_expires_at: "2026-12-01T00:00:00Z", account_url: "https://account.example.test/account"});
  await settings.load("entry-1");
  assert.equal(findButton(settings.element, "Renew credentials"), undefined);
  assert.equal(settings.element.querySelector("[data-hosted-connect]"), null);
  const portal = settings.element.querySelectorAll("a").find(anchor => anchor.textContent === "Open account portal");
  assert.equal(portal.href, "https://account.example.test/account");
  assert.equal(portal.rel, "noopener noreferrer");
  for (const state of ["storage_repair", "configuration_repair", "service_repair", "operation_finishing", "remote_disconnect_unconfirmed", "new_future_state"]) {
    setHandler(async () => ({...snapshot, state})); await settings.load("entry-1");
    assert.equal(settings.element.querySelector("[data-hosted-connect]"), null);
    assert.equal(findButton(settings.element, "Renew credentials"), undefined);
    assert.equal(settings.element.querySelector("[data-hosted-disconnect]") !== null, true);
  }
});

test("reconciliation-required state exposes explicit safe recovery", async () => {
  const {settings} = setup({...snapshot, state: "reconciliation_required"});
  await settings.load("entry-1");
  assert.ok(findButton(settings.element, "Check and recover connection"));
});

test("pairing instructions survive a pending manual poll but disappear on clear", async () => {
  const {settings, setHandler} = setup(); await settings.load("entry-1");
  setHandler(async () => ({...snapshot, state: "pairing_pending", pairing}));
  await settings.submit("connect", {processing_consent: true, installation_label: "Home"});
  setHandler(async () => ({...snapshot, state: "pairing_wait"}));
  await settings.submit("poll");
  assert.deepEqual(settings.pairing, pairing);
  settings.clear();
  assert.equal(settings.pairing, null);
  assert.equal(texts(settings.element).some(text => text.includes(pairing.user_code)), false);
});

test("late read and mutation responses cannot restore cleared or changed-session pairing", async () => {
  for (const change of ["clear", "user", "connection", "admin", "disconnected"]) {
    const context = setup(); const {settings, setHandler, getHass, setHass, calls} = context;
    await settings.load("entry-1");
    let finish;
    setHandler(() => new Promise(resolve => { finish = resolve; }));
    const operation = settings.submit("connect", {processing_consent: true, installation_label: "Home"});
    if (change === "clear") settings.clear();
    else if (change === "user") setHass({...getHass(), user: {id: "other", is_admin: true}});
    else if (change === "connection") setHass({...getHass(), connection: {connected: true}});
    else if (change === "admin") setHass({...getHass(), user: {id: "owner", is_admin: false}});
    else setHass({...getHass(), connection: {...getHass().connection, connected: false}});
    settings.syncSession();
    finish({...snapshot, state: "pairing_pending", pairing}); await operation;
    assert.equal(settings.pairing, null, change);
    assert.equal(settings.snapshot, null, change);
    assert.equal(settings.busy, false, change);
    assert.equal(calls.length, 2);
  }
  const {settings, setHandler} = setup();
  let finish;
  setHandler(() => new Promise(resolve => { finish = resolve; }));
  const loading = settings.load("entry-1"); settings.clear(); finish(snapshot); await loading;
  assert.equal(settings.snapshot, null);
});

test("non-administrators cannot invoke reads or actions and load errors use fixed text", async () => {
  const {settings, getHass, setHass, setHandler, calls} = setup();
  setHass({...getHass(), user: {is_admin: false}});
  await settings.load("entry-1"); await settings.submit("disconnect");
  assert.equal(calls.length, 0);
  assert.equal(texts(settings.element).some(text => /administrator/.test(text)), true);
  setHass({...getHass(), user: {id: "owner", is_admin: true}});
  setHandler(async () => { throw {message: "secret raw provider data"}; });
  await settings.load("entry-1");
  assert.equal(texts(settings.element).some(text => /secret raw/.test(text)), false);
  assert.equal(texts(settings.element).some(text => /Could not load/.test(text)), true);
});


test("socket disconnect clears codes immediately and reconnect never repeats an action", async () => {
  const listeners = new Map();
  const connection = {connected: true,
    addEventListener: (name, callback) => listeners.set(name, callback),
    removeEventListener: (name, callback) => { if (listeners.get(name) === callback) listeners.delete(name); },
  };
  const {settings, getHass, setHass, setHandler, calls} = setup();
  setHass({...getHass(), connection});
  await settings.load("entry-1");
  setHandler(async () => ({...snapshot, state: "pairing_pending", pairing}));
  await settings.submit("connect", {processing_consent: true, installation_label: "Home"});
  const count = calls.length;
  listeners.get("disconnected")();
  assert.equal(settings.pairing, null);
  assert.equal(settings.snapshot, null);
  await settings.load("entry-1");
  assert.equal(calls.length, count);
  setHandler(async () => snapshot);
  listeners.get("ready")();
  await flush();
  assert.equal(calls.length, count + 1);
  await settings.load("entry-1");
  assert.equal(calls.at(-1).type, "daylight_calendar_import/hosted/get");
  assert.equal(settings.pairing, null);
  settings.stop();
  assert.equal(listeners.size, 0);
});


test("returning without a saved approval code offers fresh explicit consent and pairing", async () => {
  const {settings, setHandler, calls} = setup();
  for (const state of ["pairing_pending", "pairing_wait"]) {
    settings.clear();
    setHandler(async () => ({...snapshot, state}));
    await settings.load("entry-1");
    const form = settings.element.querySelector("[data-hosted-connect]");
    assert.ok(form);
    assert.equal(form.elements.namedItem("processing_consent").checked, false);
    assert.equal(findButton(form, "Start new connection").disabled, true);
  }
  assert.equal(calls.every(call => call.type.endsWith("/get")), true);
});


test("a settled previous operation has an explicit recovery control without mutation replay", async () => {
  const {settings, setHandler, calls} = setup();
  setHandler(async call => ({...snapshot, state: call.action === "reconcile" ? "disconnected" : "operation_finishing"}));
  await settings.load("entry-1");
  const check = findButton(settings.element, "Check and recover connection");
  assert.equal(check.disabled, false);
  assert.equal(findButton(settings.element, "Check pairing approval"), undefined);
  assert.equal(findButton(settings.element, "Renew credentials"), undefined);
  assert.equal(calls.length, 1);
  check.click(); await flush();
  assert.equal(calls.length, 2);
  assert.equal(calls[1].action, "reconcile");
  assert.equal(settings.snapshot.state, "disconnected");
});


test("socket readiness reloads safe state while open without restoring codes or actions", async () => {
  const context = setup();
  const listeners = new Map();
  context.getHass().connection.addEventListener = (event, callback) => listeners.set(event, callback);
  context.getHass().connection.removeEventListener = event => listeners.delete(event);
  await context.settings.load("entry-1");
  context.setHandler(async () => ({...snapshot, state: "pairing_pending", pairing}));
  await context.settings.submit("connect", {processing_consent: true, installation_label: "Home"});
  context.getHass().connection.connected = false;
  listeners.get("disconnected")();
  assert.equal(context.settings.pairing, null);
  context.setHandler(async () => ({...snapshot, state: "recovery_required"}));
  context.getHass().connection.connected = true;
  listeners.get("ready")();
  await flush();
  assert.equal(context.settings.snapshot.state, "recovery_required");
  assert.equal(context.calls.at(-1).type, "daylight_calendar_import/hosted/get");
  assert.equal(context.calls.filter(call => call.action).length, 1);
  assert.equal(context.settings.pairing, null);
  listeners.get("disconnected")();
  context.settings.clear(); // Navigation must not reload the closed view.
  const count = context.calls.length;
  listeners.get("ready")(); await flush();
  assert.equal(context.calls.length, count);
});

const automaticSnapshot = {...snapshot, automatic_lifecycle: true};
function subscribedContext(response = automaticSnapshot) {
  const context = setup(response);
  const subscriptions = [];
  context.getHass().connection.subscribeMessage = (callback, message) => {
    const subscription = {callback, message, closed: false};
    subscriptions.push(subscription);
    return Promise.resolve(() => { subscription.closed = true; });
  };
  return {...context, subscriptions};
}

test("new service settings enable bounded background maintenance without a checkbox", async () => {
  const missing = {...snapshot, configured: false, api_origin: null, account_origin: null, state: "not_configured"};
  const context = setup(missing);
  await context.settings.load("entry-1");
  const form = context.settings.element.querySelector("[data-hosted-configure]");
  form.elements.namedItem("api_origin").value = snapshot.api_origin;
  form.elements.namedItem("account_origin").value = snapshot.account_origin;
  assert.equal(form.elements.namedItem("automatic_lifecycle"), undefined);
  context.setHandler(async () => automaticSnapshot);
  form.submit(event()); await flush();
  assert.equal(Object.hasOwn(context.calls.at(-1), "automatic_lifecycle"), false);
  assert.equal(context.settings.element.querySelector("[data-hosted-configure]").elements.namedItem("automatic_lifecycle"), undefined);
});
test("configuration repair preserves an existing opt-out despite configured:false", async () => {
  const repairing = {...snapshot, configured: false, api_origin: null, account_origin: null,
    automatic_lifecycle: false, state: "configuration_repair"};
  const context = setup(repairing);
  await context.settings.load("entry-1");
  const form = context.settings.element.querySelector("[data-hosted-configure]");
  form.elements.namedItem("api_origin").value = snapshot.api_origin;
  form.elements.namedItem("account_origin").value = snapshot.account_origin;
  context.setHandler(async request => {
    assert.equal(Object.hasOwn(request, "automatic_lifecycle"), false);
    return {...snapshot, state: "disconnected"};
  });
  form.submit(event()); await flush();
  assert.equal(context.settings.snapshot.automatic_lifecycle, false);
  assert.equal(context.calls.length, 2);
});

test("existing legacy opt-outs require deliberate one-time upgrade", async () => {
  const state = {...snapshot, state: "connected", credential_status: "current"};
  const context = setup(state);
  await context.settings.load("entry-1");
  const upgrade = findButton(context.settings.element, "Enable automatic renewals");
  assert.ok(upgrade);
  assert.equal(context.calls.length, 1);
  const form = context.settings.element.querySelector("[data-hosted-configure]");
  context.setHandler(async () => state);
  form.submit(event()); await flush();
  assert.equal(Object.hasOwn(context.calls.at(-1), "automatic_lifecycle"), false);
  assert.equal(context.settings.snapshot.automatic_lifecycle, false);
  context.setHandler(async () => ({...state, automatic_lifecycle: true}));
  findButton(context.settings.element, "Enable automatic renewals").click(); await flush();
  assert.equal(context.calls.at(-1).automatic_lifecycle, true);
  assert.equal(findButton(context.settings.element, "Enable automatic renewals"), undefined);
});

test("admin subscription fetches fresh safe state and retains only current pending approval", async () => {
  const context = subscribedContext();
  const {settings, subscriptions} = context;
  await settings.load("entry-1"); await flush();
  assert.deepEqual(subscriptions[0].message, {type: "daylight_calendar_import/hosted/subscribe", entry_id: "entry-1"});
  context.setHandler(async message => message.action === "connect" ? {...automaticSnapshot, state: "pairing_pending", pairing} :
    {...automaticSnapshot, state: "pairing_wait"});
  await settings.submit("connect", {processing_consent: true, installation_label: "Home"});
  subscriptions[0].callback({entry_id: "entry-1"}); await flush();
  assert.equal(settings.pairing.user_code, pairing.user_code);
  assert.equal(settings.snapshot.state, "pairing_wait");
  context.setHandler(async () => ({...automaticSnapshot, state: "connected", credential_status: "current", credential_expires_at: "2026-12-01T00:00:00Z"}));
  subscriptions[0].callback({entry_id: "entry-1"}); await flush();
  assert.equal(settings.pairing, null);
  assert.equal(settings.snapshot.state, "connected");
  assert.equal(context.calls.filter(call => call.action).length, 1);
  settings.clear(); assert.equal(subscriptions[0].closed, true);
  const count = context.calls.length;
  subscriptions[0].callback({entry_id: "entry-1"}); await flush();
  assert.equal(context.calls.length, count);
});

test("late subscription and refresh cannot restore another session or older state", async () => {
  const context = subscribedContext();
  const {settings, subscriptions} = context;
  let resolveSubscription, unsubscribed = false;
  context.getHass().connection.subscribeMessage = () => new Promise(resolve => { resolveSubscription = resolve; });
  await settings.load("entry-1"); settings.clear();
  resolveSubscription(() => { unsubscribed = true; }); await flush();
  assert.equal(unsubscribed, true);
  context.getHass().connection.subscribeMessage = (callback, message) => {
    subscriptions.push({callback, message}); return Promise.resolve(() => {});
  };
  await settings.load("entry-1"); await flush();
  const finishes = [];
  context.setHandler(() => new Promise(resolve => finishes.push(resolve)));
  subscriptions[0].callback({entry_id: "entry-1"});
  subscriptions[0].callback({entry_id: "entry-1"});
  finishes[1]({...automaticSnapshot, state: "connected"}); await flush();
  finishes[0]({...automaticSnapshot, state: "pairing_pending"}); await flush();
  assert.equal(settings.snapshot.state, "connected");
  subscriptions[0].callback({entry_id: "entry-1"});
  settings.stop();
  finishes[2](automaticSnapshot); await flush();
  assert.equal(settings.snapshot, null);
});

test("subscription ignores foreign or private payloads and opt-out closes it", async () => {
  const context = subscribedContext();
  await context.settings.load("entry-1"); await flush();
  const count = context.calls.length;
  for (const payload of [{entry_id: "other"}, {entry_id: "entry-1", token: "secret"}, null]) context.subscriptions[0].callback(payload);
  await flush(); assert.equal(context.calls.length, count);
  context.setHandler(async () => snapshot);
  await context.settings.submit("configure", {...snapshot, automatic_lifecycle: false});
  assert.equal(context.subscriptions[0].closed, true);
});


test("busy outage renders and late responses preserve only the same-session reconnect intent", async () => {
  const context = setup();
  const {settings, getHass, setHandler, setHass, calls} = context;
  const listeners = new Map();
  getHass().connection.addEventListener = (event, callback) => listeners.set(event, callback);
  getHass().connection.removeEventListener = event => listeners.delete(event);
  await settings.load("entry-1");
  let finish;
  setHandler(() => new Promise(resolve => { finish = resolve; }));
  const pending = settings.submit("connect", {processing_consent: true, installation_label: "Home"});
  getHass().connection.connected = false;
  listeners.get("disconnected")();
  // The parent renders during the outage, then the interrupted call settles.
  await settings.load("entry-1");
  finish({...snapshot, state: "pairing_pending", pairing}); await pending;
  assert.equal(settings.reconnectEntry, "entry-1");
  listeners.get("disconnected")(); // Repeated outage events are harmless.
  setHandler(async () => snapshot);
  getHass().connection.connected = true;
  listeners.get("ready")(); await flush();
  assert.equal(settings.snapshot.state, "disconnected");
  assert.equal(settings.pairing, null);
  assert.equal(calls.filter(call => call.action).length, 1);
  getHass().connection.connected = false;
  listeners.get("disconnected")();
  setHass({...getHass(), user: {id: "other", is_admin: true}});
  settings.syncSession();
  assert.equal(settings.reconnectEntry, null);
  settings.stop();
});


test("automatic status updates preserve unsaved origins without rebuilding unchanged forms", async () => {
  const context = subscribedContext();
  const {settings, subscriptions, setHandler} = context;
  await settings.load("entry-1"); await flush();
  const form = settings.element.querySelector("[data-hosted-configure]");
  form.elements.namedItem("api_origin").value = "https://new-api.example.test";
  subscriptions[0].callback({entry_id: "entry-1"}); await flush();
  assert.equal(settings.element.querySelector("[data-hosted-configure]"), form);
  setHandler(async () => ({...automaticSnapshot, state: "service_unavailable"}));
  subscriptions[0].callback({entry_id: "entry-1"}); await flush();
  const changed = settings.element.querySelector("[data-hosted-configure]");
  assert.equal(changed.elements.namedItem("api_origin").value, "https://new-api.example.test");
  changed.submit(event()); await flush();
  assert.equal(context.calls.at(-1).api_origin, "https://new-api.example.test");
  assert.equal(Object.hasOwn(context.calls.at(-1), "automatic_lifecycle"), false);
});


test("live approval survives transient polling retries but clears on attention and expiry", async () => {
  const context = subscribedContext();
  const {settings, subscriptions, setHandler} = context;
  await settings.load("entry-1"); await flush();
  setHandler(async () => ({...automaticSnapshot, state: "pairing_pending", pairing}));
  await settings.submit("connect", {processing_consent: true, installation_label: "Home"});
  setHandler(async () => ({...automaticSnapshot, state: "pairing_retry"}));
  subscriptions[0].callback({entry_id: "entry-1"}); await flush();
  assert.equal(settings.pairing.user_code, pairing.user_code);
  assert.ok(texts(settings.element).includes(`Approval code: ${pairing.user_code}`));
  setHandler(async () => ({...automaticSnapshot, state: "pairing_pending"}));
  subscriptions[0].callback({entry_id: "entry-1"}); await flush();
  assert.equal(settings.pairing.user_code, pairing.user_code);
  settings.pairing = {...pairing, expires_at: "2000-01-01T00:00:00Z"};
  subscriptions[0].callback({entry_id: "entry-1"}); await flush();
  assert.equal(settings.pairing, null);
  assert.equal(settings.element.querySelector("[data-hosted-pairing]"), null);
  setHandler(async () => ({...automaticSnapshot, state: "automatic_attention_required"}));
  subscriptions[0].callback({entry_id: "entry-1"}); await flush();
  assert.equal(settings.snapshot.state, "automatic_attention_required");
  assert.equal(settings.pairing, null);
});


test("changed automatic status restores the input focused inside the owning shadow root", async () => {
  const context = subscribedContext();
  const {settings, subscriptions, setHandler} = context;
  await settings.load("entry-1"); await flush();
  const input = settings.element.querySelector("[data-hosted-configure]").elements.namedItem("api_origin");
  input.value = "https://draft-api.example.test";
  settings.element.getRootNode = () => ({activeElement: input});
  document.activeElement = {tag: "daylight-import-panel"};
  setHandler(async () => ({...automaticSnapshot, state: "service_unavailable"}));
  subscriptions[0].callback({entry_id: "entry-1"}); await flush();
  const replacement = settings.element.querySelector("[data-hosted-configure]").elements.namedItem("api_origin");
  assert.equal(replacement.value, input.value);
  assert.equal(replacement.focused, true);
  document.activeElement = null;
});


test("owner-approved reconnect uses deliberate short confirmation without checkbox forms", async () => {
  const context = setup({...snapshot, state: "repair_required"});
  const {settings, calls, setHandler} = context;
  await settings.load("entry-1");
  const form = settings.element.querySelector("[data-hosted-reconnect]");
  form.elements.namedItem("reconnect_label").value = "Kitchen";
  settings.element.querySelector("[data-hosted-configure]").elements.namedItem("api_origin").value = "https://draft.example.test";
  assert.equal(form.elements.namedItem("reconnect_consent"), undefined);
  assert.equal(form.elements.namedItem("confirm_reconnect"), undefined);
  form.submit(event()); // Pressing Enter must be prevented from navigating.
  assert.equal(calls.length, 1);
  assert.ok(settings.element.querySelector("[data-hosted-confirmation]"));
  assert.equal(settings.element.querySelector("[data-hosted-reconnect]").elements.namedItem("reconnect_label").value, "Kitchen");
  assert.equal(settings.element.querySelector("[data-hosted-reconnect]").elements.namedItem("reconnect_label").disabled, true);
  assert.ok(texts(settings.element).includes("Installation name: Kitchen"));
  findButton(settings.element, "Cancel").click();
  assert.equal(calls.length, 1);
  assert.equal(settings.element.querySelector("[data-hosted-reconnect]").elements.namedItem("reconnect_label").value, "Kitchen");
  assert.equal(settings.element.querySelector("[data-hosted-reconnect]").elements.namedItem("reconnect_label").disabled, false);
  assert.equal(settings.element.querySelector("[data-hosted-configure]").elements.namedItem("api_origin").value, "https://draft.example.test");
  findButton(settings.element, "Reconnect").click();
  setHandler(async () => ({...snapshot, state: "reconnect_pending", pairing}));
  findButton(settings.element, "Agree & reconnect").click(); await flush();
  assert.deepEqual(calls.at(-1), {type: "daylight_calendar_import/hosted/action", entry_id: "entry-1", action: "reconnect", processing_consent: true, installation_label: "Kitchen", confirm_reconnect: true});
  assert.equal(settings.pairing.user_code, pairing.user_code);
  assert.equal(findButton(settings.element, "Check pairing approval").disabled, false);
  settings.clear(); assert.equal(settings.pairing, null);
  for (const confirm_reconnect of [undefined, false, 1]) {
    await assert.rejects(() => runHostedAction({callWS: () => { throw Error("No request"); }}, "entry-1", "reconnect", {processing_consent: true, installation_label: "Home", confirm_reconnect}), /Confirm/);
  }
});

test("pristine reconnect result routes directly to a usable first connection form", async () => {
  const context = setup();
  await context.settings.load("entry-1");
  context.setHandler(async message => message.action === "reconnect" ? {...snapshot, state: "first_connection_required"} : {...snapshot, state: "pairing_pending", pairing});
  await context.settings.submit("reconnect", {processing_consent: true, installation_label: "Home", confirm_reconnect: true});
  assert.equal(context.settings.snapshot.state, "first_connection_required");
  assert.equal(context.settings.element.querySelector("[data-hosted-reconnect]"), null);
  const first = context.settings.element.querySelector("[data-hosted-connect]");
  assert.ok(first);
  const consent = first.elements.namedItem("processing_consent");
  consent.checked = true; consent.change();
  first.submit(event()); await flush();
  assert.equal(context.calls.at(-1).action, "connect");
  assert.equal(context.settings.pairing.user_code, pairing.user_code);
});

function guidedSetup(state = snapshot) {
  const fixture = setup(state);
  const timers = new Map();
  let next = 0;
  fixture.settings.schedule = (callback, delay) => { const id = ++next; timers.set(id, {callback, delay}); return id; };
  fixture.settings.cancel = id => timers.delete(id);
  fixture.tick = async () => {
    const [id, timer] = timers.entries().next().value;
    timers.delete(id); timer.callback(); await flush();
    return timer.delay;
  };
  fixture.timers = timers;
  return fixture;
}

test("guided polling preserves confirmation until the connection meaningfully changes", async () => {
  const h = guidedSetup({...snapshot, state: "pairing_pending"});
  await h.settings.load("entry-1");
  findButton(h.settings.element, "Reconnect").click();
  assert.equal(h.settings.confirmation.kind, "reconnect");
  h.setHandler(async () => ({...snapshot, state: "pairing_wait"}));
  await h.tick();
  assert.equal(h.settings.confirmation.kind, "reconnect");
  assert.ok(findButton(h.settings.element, "Agree & reconnect"));
  h.setHandler(async () => ({...snapshot, state: "candidate_saved"}));
  await h.tick();
  assert.equal(h.settings.confirmation, null);
  h.settings.stop();
});

test("guided connection polls at the advertised interval then verifies without maintenance opt-in", async () => {
  const h = guidedSetup(); await h.settings.load("entry-1");
  assert.equal(h.timers.size, 0);
  h.setHandler(async request => request.action === "connect" ? {...snapshot, state: "pairing_pending", pairing} :
    request.action === "poll" ? {...snapshot, state: "candidate_saved"} :
    {...snapshot, state: "connected", credential_status: "current"});
  await h.settings.submit("connect", {processing_consent: true, installation_label: "Test"});
  assert.equal(await h.tick(), 5000);
  assert.equal(await h.tick(), 1000);
  assert.equal(h.settings.snapshot.state, "connected");
  assert.equal(h.timers.size, 0);
  assert.deepEqual(h.calls.slice(1).map(call => call.action), ["connect", "poll", "reconcile"]);
  assert.equal(h.settings.snapshot.automatic_lifecycle, false);
  h.settings.stop();
});

test("startup verifies saved credentials once and stops on owner repair or uncertain failure", async () => {
  const h = guidedSetup({...snapshot, state: "recovery_required"});
  await h.settings.load("entry-1");
  h.setHandler(async () => ({...snapshot, state: "repair_required"}));
  await h.tick(); assert.equal(h.timers.size, 0);
  assert.equal(h.calls.at(-1).action, "reconcile");
  h.setHandler(async () => ({...snapshot, state: "recovery_required"}));
  await h.settings.load("entry-1");
  h.setHandler(async () => { throw Error("private"); });
  await h.tick(); assert.equal(h.timers.size, 0);
  assert.equal(h.settings.error.includes("private"), false);
});

test("guided work is cancelled on navigation, identity change and disconnect", async () => {
  for (const change of ["stop", "identity", "disconnect"]) {
    const h = guidedSetup({...snapshot, state: "recovery_required"});
    await h.settings.load("entry-1");
    const callback = [...h.timers.values()][0].callback;
    if (change === "stop") h.settings.stop();
    else {
      h.setHass({...h.getHass(), ...(change === "identity" ? {user: {id: "other", is_admin: true}} : {connection: {connected: false}})});
      h.settings.syncSession();
    }
    callback(); await flush();
    assert.equal(h.calls.length, 1);
    assert.equal(h.timers.size, 0);
  }
});

test("expired codes and retry budgets stop guided work; backend maintenance owns its own work", async () => {
  const h = guidedSetup(); await h.settings.load("entry-1");
  h.setHandler(async () => ({...snapshot, state: "pairing_pending", pairing: {...pairing, expires_at: "2020-01-01T00:00:00Z"}}));
  await h.settings.submit("connect", {processing_consent: true, installation_label: "Test"});
  assert.equal(h.settings.pairing, null); assert.equal(h.timers.size, 1);
  assert.equal(h.settings.error, null);
  h.settings.error = null; h.settings.snapshot = {...snapshot, state: "pairing_pending"};
  h.settings.guidedSteps = 124; h.settings._guide(); assert.equal(h.timers.size, 0);
  h.settings.guidedSteps = 0; h.settings.snapshot.automatic_lifecycle = true;
  h.settings._guide(); assert.equal(h.timers.size, 0);
});

test("guided checks preserve draft service origins, replacement fields and focus", async () => {
  const h = guidedSetup({...snapshot, state: "pairing_pending"});
  await h.settings.load("entry-1");
  let field = h.settings.element.querySelectorAll("input").find(input => input.name === "api_origin");
  field.value = "https://draft.example.test";
  globalThis.document.activeElement = field;
  const name = h.settings.element.querySelectorAll("input").find(input => input.name === "reconnect_label");
  name.value = "Replacement draft";
  h.setHandler(async () => ({...snapshot, state: "pairing_pending"}));
  await h.tick();
  field = h.settings.element.querySelectorAll("input").find(input => input.name === "api_origin");
  assert.equal(field.value, "https://draft.example.test");
  assert.equal(field.focused, true);
  assert.equal(h.settings.element.querySelectorAll("input").find(input => input.name === "reconnect_label").value, "Replacement draft");
  globalThis.document.activeElement = null;
  h.settings.stop();
});

test("owner-approved reconnect completes on the page even with background maintenance enabled", async () => {
  for (const restored of [false, true]) {
    const h = guidedSetup({...snapshot, automatic_lifecycle: true, state: restored ? "reconnect_pending" : "connected"});
    await h.settings.load("entry-1");
    h.setHandler(async request => ({...snapshot, automatic_lifecycle: true, state:
      request.action === "reconnect" ? "reconnect_pending" : request.action === "poll" ? "candidate_saved" : "connected",
      ...(request.action === "reconnect" ? {pairing} : {})}));
    if (!restored) await h.settings.submit("reconnect", {processing_consent: true, installation_label: "Replacement", confirm_reconnect: true});
    await h.tick(); await h.tick();
    assert.equal(h.settings.snapshot.state, "connected");
    assert.equal(h.timers.size, 0);
    assert.deepEqual(h.calls.slice(restored ? 1 : 2).map(call => call.action), ["poll", "reconcile"]);
    h.settings.stop();
  }
});


test("saved reconnect progress resumes polling and verification after reopening at every phase", async () => {
  for (const state of ["pairing_pending", "pairing_wait", "pairing_retry", "candidate_saved", "recovery_required"]) {
    const h = guidedSetup({...snapshot, automatic_lifecycle: true, reconnect_in_progress: true, state});
    await h.settings.load("entry-1");
    assert.equal(h.settings.pairing, null);
    assert.equal(h.timers.size, 1);
    h.setHandler(async request => ({...snapshot, automatic_lifecycle: true,
      reconnect_in_progress: request.action === "poll", state: request.action === "poll" ? "candidate_saved" : "connected"}));
    await h.tick();
    if (h.settings.snapshot.state === "candidate_saved") await h.tick();
    assert.equal(h.settings.snapshot.state, "connected");
    assert.equal(h.settings.guidedReconnect, false);
    assert.equal(h.timers.size, 0);
    assert.deepEqual(h.calls.slice(1).map(call => call.action),
      ["candidate_saved", "recovery_required"].includes(state) ? ["reconcile"] : ["poll", "reconcile"]);
    h.settings.stop();
  }
});

test("saved reconnect flag is boolean and terminal states never resume issuance", async () => {
  assert.throws(() => validateHostedState({...snapshot, reconnect_in_progress: "yes"}));
  for (const state of ["fresh_pairing_required", "reconciliation_required", "disconnected", "operation_finishing"]) {
    const h = guidedSetup({...snapshot, automatic_lifecycle: true, reconnect_in_progress: true, state});
    await h.settings.load("entry-1");
    assert.equal(h.timers.size, 0);
    assert.equal(h.calls.length, 1);
    h.settings.stop();
  }
});

test("browser ready resumes saved reconnect without restoring secrets or starting pairing", async () => {
  const h = guidedSetup({...snapshot, automatic_lifecycle: true, reconnect_in_progress: true, state: "pairing_wait"});
  const listeners = new Map();
  h.getHass().connection.addEventListener = (event, callback) => listeners.set(event, callback);
  h.getHass().connection.removeEventListener = event => listeners.delete(event);
  await h.settings.load("entry-1");
  h.getHass().connection.connected = false;
  listeners.get("disconnected")();
  assert.equal(h.timers.size, 0);
  h.getHass().connection.connected = true;
  listeners.get("ready")(); await flush();
  assert.equal(h.settings.pairing, null);
  assert.equal(h.timers.size, 1);
  h.setHandler(async request => ({...snapshot, automatic_lifecycle: true, reconnect_in_progress: request.action === "poll",
    state: request.action === "poll" ? "candidate_saved" : "connected"}));
  await h.tick(); await h.tick();
  assert.deepEqual(h.calls.filter(call => call.action).map(call => call.action), ["poll", "reconcile"]);
  h.settings.stop();
});

test("expired reconnect is classified automatically and uncertain exchange never gets replayed", async () => {
  const h = guidedSetup({...snapshot, automatic_lifecycle: true, reconnect_in_progress: true, state: "pairing_wait"});
  await h.settings.load("entry-1");
  h.setHandler(async () => ({...snapshot, automatic_lifecycle: true, reconnect_in_progress: true, state: "fresh_pairing_required"}));
  await h.tick();
  assert.equal(h.timers.size, 0);
  assert.equal(h.settings.snapshot.state, "fresh_pairing_required");
  assert.deepEqual(h.calls.filter(call => call.action).map(call => call.action), ["poll"]);
  h.settings.stop();
});

test("expired Cloud access keeps the account link and offers a status recheck", async () => {
  const {settings, getHass, setHandler, calls} = setup({...snapshot, state: "checking_access"});
  let notify;
  getHass().connection.subscribeMessage = async callback => {
    notify = callback;
    return () => {};
  };
  await settings.load("entry-1");
  const unavailable = {...snapshot, state: "access_unavailable"};
  setHandler(async () => unavailable);
  notify({entry_id: "entry-1"});
  await flush();

  assert.match(settings.element.querySelector("[role=status]").textContent, /connection is saved.*access is unavailable/i);
  assert.equal(settings.element.querySelector("a").href, snapshot.account_origin + "/account");
  assert.equal(findButton(settings.element, "Check and recover connection"), undefined);
  assert.equal(settings.element.querySelector("[data-hosted-connect]"), null);

  setHandler(async () => ({...snapshot, state: "connected"}));
  findButton(settings.element, "Check access again").click();
  await flush();
  assert.equal(calls.at(-1).action, "reconcile");
  assert.match(settings.element.querySelector("[role=status]").textContent, /securely connected/i);
});


test("hosted email polling requires an explicit settings choice", async () => {
  const calls = [];
  const hass = {callWS: async request => {
    calls.push(request);
    return {...snapshot, delivery_polling: request.delivery_polling};
  }};
  for (const enabled of [true, false]) {
    const result = await configureHostedService(
      hass, snapshot.entry_id, snapshot.api_origin, snapshot.account_origin, undefined, enabled,
    );
    assert.equal(result.delivery_polling, enabled);
    assert.equal(calls.at(-1).delivery_polling, enabled);
    assert.equal(Object.hasOwn(calls.at(-1), "automatic_lifecycle"), false);
  }
  assert.throws(() => validateHostedState({...snapshot, delivery_polling: "true"}));
});


test("retrying an uncertain delivery requires deliberate confirmation", async () => {
  const calls = [];
  const hass = {callWS: async request => { calls.push(request); return snapshot; }};
  await assert.rejects(runHostedAction(hass, snapshot.entry_id, "retry_delivery"), /confirm/i);
  await runHostedAction(hass, snapshot.entry_id, "retry_delivery", {confirm_delivery_retry: true});
  assert.equal(calls[0].confirm_delivery_retry, true);
  assert.equal(calls[0].action, "retry_delivery");
});

test("paid subscription automatically loads without enabling the durable parser", async () => {
  const state = {...snapshot, state: "connected", credential_status: "current",
    credential_expires_at: "2099-01-01T00:00:00Z"};
  const commercial_status = {billing: {state: "active", trial_remaining: 20, paid_remaining: 100,
    trial_ends_at: "2098-01-03T00:00:00Z", period_ends_at: "2098-01-11T14:26:13Z", grace_ends_at: null},
    capabilities: {managed_ai: false, new_email_intake: false, accepted_source_drain: true},
    drain_cutoff_at: "2098-01-11T14:26:13Z", account_url: "https://account.example.test/account"};
  const {settings, calls, setHandler} = setup(state);
  let release;
  setHandler(async message => message.action === "account"
    ? new Promise(resolve => { release = resolve; }) : state);
  await settings.load("entry-1");
  assert.equal(calls.filter(message => message.action === "account").length, 1);
  await settings._refreshAutomatic();
  assert.equal(calls.filter(message => message.action === "account").length, 1);
  assert.ok(texts(settings.element).includes("Loading subscription…"));
  release({...state, commercial_status});
  await flush();
  for (const expected of ["Paid plan active", "100 of 100 successful parses remaining",
    "Currently unavailable: Managed AI, New email forwarding."]) {
    assert.ok(texts(settings.element).includes(expected), expected);
  }
  assert.ok(texts(settings.element).some(text => text.startsWith("Allowance resets")));
  assert.ok(!texts(settings.element).some(text => text.includes("20 of 20")));
  assert.ok(findButton(settings.element, "Enable durable managed parsing"));
  assert.ok(calls.every(message => message.action === undefined || message.action === "account"));

  setHandler(async () => { throw new Error("service unavailable"); });
  await settings._loadAccount({refresh: true});
  assert.ok(texts(settings.element).includes("Could not refresh. Showing the last known status."));
  assert.ok(texts(settings.element).includes("100 of 100 successful parses remaining"));
  assert.ok(!texts(settings.element).some(text => text.startsWith("Currently unavailable")));
  assert.ok(findButton(settings.element, "Retry subscription status"));
  settings.clear();
  assert.ok(!texts(settings.element).includes("100 of 100 successful parses remaining"));
});

test("subscription fetch failures are retryable and late results cannot cross entries", async () => {
  const state = {...snapshot, state: "connected", credential_status: "current",
    credential_expires_at: "2099-01-01T00:00:00Z"};
  const {settings, calls, setHandler} = setup(state);
  setHandler(async message => {
    if (message.action === "account") throw new Error("unavailable");
    return state;
  });
  await settings.load("entry-1");
  await flush();
  assert.ok(texts(settings.element).includes("Subscription status unavailable"));
  let release;
  setHandler(async message => message.action === "account"
    ? new Promise(resolve => { release = resolve; }) : {...snapshot, entry_id: message.entry_id});
  findButton(settings.element, "Retry subscription status").click();
  await flush();
  assert.equal(calls.filter(message => message.action === "account").length, 2);
  await settings.load("entry-2");
  release({...state, commercial_status: {billing: {state: "active"}}});
  await flush();
  assert.ok(texts(settings.element).includes("Subscription details are available after the connection is verified."));
  assert.ok(!texts(settings.element).includes("Invitation-only alpha active"));
});

test("subscription separates status, dates and available allowance by billing state", async () => {
  const state = {...snapshot, state: "connected", credential_status: "current",
    credential_expires_at: "2099-01-01T00:00:00Z"};
  const date = "2098-01-10T00:00:00Z";
  for (const [billing, label, deadlineLabel, balance] of [
    [{state:"active"}, "Invitation-only alpha active", "Alpha access ends", null],
    [{state:"capped"}, "Invitation-only alpha · Allowance used", "Alpha access ends", null],
    [{state:"trial",trial_ends_at:date,trial_remaining:12}, "Trial active", "Trial ends", "12 of 20"],
    [{state:"grace",period_ends_at:date,grace_ends_at:date,paid_remaining:36},
      "Payment needs attention", "Payment grace ends", "36 of 100"],
    [{state:"active",period_ends_at:date,cancel_at_period_end:true,paid_remaining:86},
      "Paid plan ends this period", "Access ends", "86 of 100"],
    [{state:"drain",period_ends_at:date,paid_remaining:36}, "Paid plan ended", "Access ended", null],
    [{state:"expired",trial_ends_at:date,trial_remaining:12}, "Trial ended", "Access ended", null],
    [{state:"incomplete"}, "Subscription awaiting payment", null, null],
    [{state:"unavailable"}, "No active plan", null, null],
  ]) {
    const {settings, setHandler} = setup(state);
    setHandler(async message => message.action === "account"
      ? {...state, commercial_status: {billing, drain_cutoff_at:date}} : state);
    await settings.load("entry-1");
    await flush();
    const shown = texts(settings.element);
    assert.ok(shown.includes(label), label);
    assert.equal(shown.some(text => text.includes("successful parses remaining")), Boolean(balance), label);
    if (balance) assert.ok(shown.some(text => text.startsWith(balance)), label);
    if (deadlineLabel) assert.ok(shown.some(text => text.startsWith(deadlineLabel)), label);
  }
});

test("a successful visible subscription refreshes once per interval and stops on navigation", async () => {
  const state = {...snapshot, state: "connected", credential_status: "current",
    credential_expires_at: "2099-01-01T00:00:00Z"};
  let callback = null, cancelled = false, remaining = 100;
  const {settings, calls, setHandler} = setup(state, {
    schedule: (work, delay) => {
      assert.equal(delay, 5 * 60 * 1000);
      callback = work;
      return 1;
    },
    cancel: () => { cancelled = true; },
  });
  setHandler(async message => message.action === "account" ? {...state, commercial_status: {
    billing: {state: "active", paid_remaining: remaining, period_ends_at: "2098-01-11T00:00:00Z"},
  }} : state);
  await settings.load("entry-1");
  await flush();
  assert.ok(texts(settings.element).includes("100 of 100 successful parses remaining"));
  assert.ok(findButton(settings.element, "Refresh subscription"));
  remaining = 99;
  callback();
  await flush();
  assert.ok(texts(settings.element).includes("99 of 100 successful parses remaining"));
  assert.equal(calls.filter(message => message.action === "account").length, 2);
  settings.clear();
  assert.equal(cancelled, true);
  callback();
  await flush();
  assert.equal(calls.filter(message => message.action === "account").length, 2);
});
