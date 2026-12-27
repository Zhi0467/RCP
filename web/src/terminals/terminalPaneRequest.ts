let requested = false;
const listeners = new Set<() => void>();

/** Asks the chat on screen, or the next one shown, to open its terminal pane. */
export function openTerminalPane() {
  requested = true;
  listeners.forEach((listener) => listener());
}

export function takeTerminalPaneRequest(): boolean {
  const taken = requested;
  requested = false;
  return taken;
}

export function subscribeTerminalPaneRequest(listener: () => void) {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

/** Whether the address is a link to the former Terminals page, which now names the chats. */
export function takeTerminalsLink(): boolean {
  const [path, query = ""] = window.location.hash.split("?");
  const params = new URLSearchParams(query);
  if (params.get("view") !== "terminals") return false;
  params.set("view", "chats");
  window.history.replaceState(window.history.state, "", `${path}?${params}`);
  return true;
}
