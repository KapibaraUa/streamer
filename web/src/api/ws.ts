import type { EventType, ServerEvent } from "./types";

type Handler = (event: ServerEvent) => void;

const handlers = new Map<EventType, Set<Handler>>();
let socket: WebSocket | null = null;
let retryMs = 1000;
let stopped = false;

export type ConnectionState = "connecting" | "open" | "closed";
const stateListeners = new Set<(s: ConnectionState) => void>();

function setState(s: ConnectionState): void {
  stateListeners.forEach((fn) => fn(s));
}

/** Подписка на тип события; возвращает функцию отписки. */
export function on(type: EventType, handler: Handler): () => void {
  let set = handlers.get(type);
  if (!set) {
    set = new Set();
    handlers.set(type, set);
  }
  set.add(handler);
  return () => set?.delete(handler);
}

export function onConnectionState(fn: (s: ConnectionState) => void): () => void {
  stateListeners.add(fn);
  return () => stateListeners.delete(fn);
}

/** Подключение с переподключением (пауза растёт до 15 с). */
export function connect(): void {
  stopped = false;
  const url = `${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/ws`;
  setState("connecting");
  socket = new WebSocket(url);
  socket.onopen = () => {
    retryMs = 1000;
    setState("open");
  };
  socket.onmessage = (msg) => {
    const event = JSON.parse(String(msg.data)) as ServerEvent;
    handlers.get(event.type)?.forEach((fn) => fn(event));
  };
  socket.onclose = () => {
    socket = null;
    setState("closed");
    if (stopped) return;
    setTimeout(connect, retryMs);
    retryMs = Math.min(retryMs * 2, 15000);
  };
}

export function disconnect(): void {
  stopped = true;
  socket?.close();
}
