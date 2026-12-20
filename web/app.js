const byId = (id) => document.getElementById(id);
const interfaceSelect = byId("interfaceSelect");
const hardwareSelect = byId("hardwareSelect");
const buildButton = byId("buildButton");
const startButton = byId("startButton");
const stopButton = byId("stopButton");
let lastState = null;
const stoppingListenerPids = new Set();

async function requestJson(path, options = {}) {
  const response = await fetch(path, {
    cache: "no-store",
    headers: { "Content-Type": "application/json", ...(options.headers || {}) },
    ...options,
  });
  const body = await response.json();
  if (!response.ok || body.ok === false) {
    throw new Error(body.error || body.message || `Request failed with status ${response.status}.`);
  }
  return body;
}

function showMessage(id, text) {
  const box = byId(id);
  box.textContent = text;
  box.hidden = !text;
}

function platformHelp(platform) {
  if (platform === "macOS") {
    return "Install Python 3 and CC65. Make sure ca65 and ld65 are available in your shell PATH.";
  }
  if (platform === "Windows") {
    return "Install Python 3 and CC65. Make sure ca65.exe and ld65.exe are available in PATH, then restart this app.";
  }
  if (platform === "Linux") {
    return "Install Python 3 and CC65. Make sure ca65 and ld65 are available in your shell PATH.";
  }
  return "This app uses Python 3 and the CC65 tools ca65 and ld65. Add them to PATH before building the PRG.";
}

function updateTool(name, found) {
  const element = byId(`${name}Status`);
  element.textContent = found ? "Available" : "Not found";
  element.className = found ? "ok" : "missing";
}

function renderInterfaces(interfaces, currentAddress = "") {
  interfaceSelect.replaceChildren(new Option("Choose a network address…", ""));
  for (const item of interfaces) {
    const option = new Option(item.label, item.ip);
    option.dataset.interface = item.interface;
    interfaceSelect.add(option);
  }
  if (currentAddress && interfaces.some((item) => item.ip === currentAddress)) {
    interfaceSelect.value = currentAddress;
  }
  if (!interfaces.length) {
    interfaceSelect.replaceChildren(new Option("No active IPv4 address found", ""));
  }
}

function updateHardwareUI() {
  const swiftlink = hardwareSelect.value === "swiftlink";
  byId("networkFields").hidden = swiftlink;
  byId("swiftlinkSettings").hidden = !swiftlink;
  interfaceSelect.required = !swiftlink;
  byId("buildButton").textContent = `Save settings and build ${swiftlink ? "SwiftLink" : "NodeMCU"} PRG`;
  byId("quickNetworkStep").querySelector("div").textContent = swiftlink
    ? "In VICE, enable ACIA SwiftLink at $DE00, use NMI, and set Serial 3 to 127.0.0.1:25232. The PRG sets ACIA speed to 38400."
    : "Choose the computer address on the same local network as your modem.";
  byId("quickKeepBridge").innerHTML = swiftlink
    ? "<strong>Keep the bridge open.</strong> VICE and the helper bridge must run on this computer. The C64 keeps its TCP connection open to receive replies."
    : "<strong>Keep the bridge open.</strong> The computer and C64 modem must stay on the same reachable network. The C64 keeps its TCP connection open to receive replies.";
  byId("networkNote").innerHTML = swiftlink
    ? "The VICE Serial 3 device connects to <span class=\"inline-code\">127.0.0.1:25232</span>. The Python helper listens on that port at <span class=\"inline-code\">0.0.0.0:25232</span>."
    : "The bridge listens on all IPv4 interfaces at <span class=\"inline-code\">0.0.0.0:25232</span>. The C64 PRG connects to the selected address. Your operating system firewall may ask whether Python can accept local network connections.";
  byId("networkNoteExtra").textContent = swiftlink
    ? "Keep VICE and this helper on the same computer; the PRG uses the local loopback address."
    : "Use a stable address for the computer, such as a DHCP reservation in your router, so the C64 PRG keeps pointing to the right place.";
  byId("platformBanner").textContent = lastState?.platform
    ? `Detected system: ${lastState.platform}. ${swiftlink ? "The VICE build uses the local Serial 3 TCP device." : "Choose an IPv4 address assigned to this computer."}`
    : byId("platformBanner").textContent;
  if (swiftlink) showMessage("formError", "");
  else if (interfaceSelect.options.length === 1 && interfaceSelect.options[0].text === "No active IPv4 address found") {
    showMessage("formError", "Connect this computer to a network for the NodeMCU build, or select VICE SwiftLink.");
  } else {
    showMessage("formError", "");
  }
}

function renderState(state) {
  lastState = state;
  const ready = Boolean(state.prg_exists);
  const conflicts = Array.isArray(state.port_conflicts) ? state.port_conflicts : [];
  byId("prgName").textContent = ready ? state.prg_name : "No PRG built yet";
  byId("prgPath").textContent = ready ? state.prg_path : "Build the program after entering your settings.";
  byId("buildBadge").textContent = ready ? "Ready" : "Not ready";
  byId("buildBadge").className = ready ? "badge badge-ready" : "badge badge-muted";
  startButton.disabled = !ready || state.bridge_running || conflicts.length > 0;
  stopButton.disabled = !state.bridge_running;
  byId("listenAddress").textContent = state.bridge_running
    ? `Listen ${state.listen_address} | PRG target ${state.prg_target_address}`
    : "";

  const panel = byId("bridgeStatus");
  if (state.c64_connected) {
    panel.dataset.state = "connected";
    byId("statusTitle").textContent = "C64 connection active";
    byId("statusText").textContent = "The C64 link is open. Messages go to Telegram, and incoming chat text is sent back to the C64 REPLY row.";
  } else if (state.bridge_running) {
    panel.dataset.state = "waiting";
    byId("statusTitle").textContent = "Bridge ready, waiting for the C64";
    byId("statusText").textContent = `The helper listens on ${state.listen_address} and polls Telegram replies. The C64 PRG connects to ${state.prg_target_address}. Keep this page open while using the C64.`;
  } else {
    panel.dataset.state = "stopped";
    byId("statusTitle").textContent = "Bridge is stopped";
    byId("statusText").textContent = ready ? "Start the helper, then load the generated PRG on the C64." : "Build the PRG and start the helper when you are ready.";
  }

  const conflictPanel = byId("portConflictPanel");
  const conflictList = byId("portConflictList");
  conflictPanel.hidden = state.bridge_running || conflicts.length === 0;
  conflictList.replaceChildren();
  for (const conflict of conflicts) {
    const row = document.createElement("div");
    row.className = "port-conflict-row";

    const details = document.createElement("div");
    details.className = "port-conflict-details";
    const name = document.createElement("strong");
    name.textContent = `${conflict.name || "Unknown process"} (PID ${conflict.pid})`;
    const address = document.createElement("span");
    address.textContent = `Listening on ${conflict.listen_ip || "an IPv4 address"}:${state.port || 25232}`;
    details.append(name, address);
    if (conflict.details) {
      const processDetails = document.createElement("span");
      processDetails.textContent = conflict.details;
      details.append(processDetails);
    }
    row.append(details);

    if (conflict.can_stop) {
      const button = document.createElement("button");
      button.type = "button";
      button.className = "danger-button";
      button.textContent = stoppingListenerPids.has(conflict.pid) ? "Stopping…" : "Stop process";
      button.disabled = stoppingListenerPids.has(conflict.pid);
      button.addEventListener("click", () => stopPortListener(conflict));
      row.append(button);
    } else {
      const note = document.createElement("span");
      note.className = "cannot-stop-note";
      note.textContent = "Ownership cannot be verified for stopping";
      row.append(note);
    }
    conflictList.append(row);
  }

  byId("activityLog").textContent = state.logs.length ? state.logs.join("\n") : "No bridge activity yet.";
}

async function stopPortListener(conflict) {
  const description = `${conflict.name || "Unknown process"} (PID ${conflict.pid})`;
  if (!window.confirm(`Stop ${description}, which is using TCP port 25232?`)) return;
  stoppingListenerPids.add(conflict.pid);
  await refreshState();
  try {
    const result = await requestJson("/api/port/stop", {
      method: "POST",
      body: JSON.stringify({ pid: conflict.pid, process_started: conflict.process_started }),
    });
    showMessage("formSuccess", result.message);
  } catch (error) {
    showMessage("formError", error.message);
  } finally {
    stoppingListenerPids.delete(conflict.pid);
    await refreshState();
  }
}

async function refreshState() {
  try {
    const state = await requestJson("/api/state");
    renderState(state);
  } catch (error) {
    showMessage("formError", error.message);
  }
}

async function initialize() {
  try {
    const bootstrap = await requestJson("/api/bootstrap");
    byId("platformName").textContent = bootstrap.platform;
    byId("platformBanner").textContent = `Detected system: ${bootstrap.platform}. Choose an IPv4 address assigned to this computer.`;
    byId("toolHelp").textContent = platformHelp(bootstrap.platform);
    updateTool("ca65", Boolean(bootstrap.tools.ca65));
    updateTool("ld65", Boolean(bootstrap.tools.ld65));
    if (bootstrap.network_error) showMessage("formError", bootstrap.network_error);
    const state = await requestJson("/api/state");
    const savedIp = state.configured_ip || "";
    renderInterfaces(bootstrap.interfaces, savedIp);
    hardwareSelect.value = state.hardware || "nodemcu";
    renderState(state);
    updateHardwareUI();
  } catch (error) {
    byId("platformBanner").textContent = "Could not reach the local setup service. Restart run_configurator.py and reload this page.";
    showMessage("formError", error.message);
  }
}

buildButton.addEventListener("click", async () => {
  showMessage("formError", "");
  showMessage("formSuccess", "");
  const ip = interfaceSelect.value;
  const hardware = hardwareSelect.value;
  const token = byId("tokenInput").value.trim();
  const chatId = byId("chatIdInput").value.trim();
  if ((hardware === "nodemcu" && !ip) || !token || !chatId) {
    showMessage("formError", hardware === "nodemcu"
      ? "Choose a network address and enter both Telegram fields."
      : "Enter both Telegram fields.");
    return;
  }
  if (!/^-?\d{1,32}$/.test(chatId)) {
    showMessage("formError", "Enter the numeric Telegram chat ID. Usernames are not accepted.");
    return;
  }
  buildButton.disabled = true;
  byId("buildProgress").hidden = false;
  try {
    const result = await requestJson("/api/configure", {
      method: "POST",
      body: JSON.stringify({ ip, token, chat_id: chatId, hardware }),
    });
    showMessage("formSuccess", `${result.message} The bridge settings are stored locally.`);
    byId("tokenInput").value = "";
    byId("chatIdInput").value = "";
    await refreshState();
  } catch (error) {
    showMessage("formError", error.message);
  } finally {
    buildButton.disabled = false;
    byId("buildProgress").hidden = true;
  }
});

hardwareSelect.addEventListener("change", updateHardwareUI);

startButton.addEventListener("click", async () => {
  showMessage("formError", "");
  try {
    await requestJson("/api/bridge/start", { method: "POST", body: "{}" });
    await refreshState();
  } catch (error) {
    showMessage("formError", error.message);
  }
});

stopButton.addEventListener("click", async () => {
  try {
    await requestJson("/api/bridge/stop", { method: "POST", body: "{}" });
    await refreshState();
  } catch (error) {
    showMessage("formError", error.message);
  }
});

byId("showTokenButton").addEventListener("click", () => {
  const input = byId("tokenInput");
  const visible = input.type === "password";
  input.type = visible ? "text" : "password";
  byId("showTokenButton").textContent = visible ? "Hide" : "Show";
  byId("showTokenButton").setAttribute("aria-pressed", String(visible));
});

initialize();
window.setInterval(refreshState, 1500);
