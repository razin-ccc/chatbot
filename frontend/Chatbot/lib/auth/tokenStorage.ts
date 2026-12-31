const AUTH_CHANNEL_NAME = "auth";
const REFRESH_BUFFER_MS = 60_000;

let accessTokenMemory: string | null = null;
let accessTokenExpiryMemory = 0;

function parseJwtExpiry(token: string): number | null {
  try {
    const parts = token.split(".");
    if (parts.length < 2) return null;
    const base64 = parts[1].replace(/-/g, "+").replace(/_/g, "/");
    const padded = base64 + "=".repeat((4 - (base64.length % 4)) % 4);
    const payload = JSON.parse(atob(padded));
    return typeof payload.exp === "number" ? payload.exp * 1000 : null;
  } catch {
    return null;
  }
}

export function getStoredAccessToken(): string | null {
  if (typeof window === "undefined") return null;
  return accessTokenMemory;
}

export function getAccessTokenExpiry(): number {
  if (typeof window === "undefined") return 0;
  return accessTokenExpiryMemory;
}

export function isAccessTokenExpiringSoon(): boolean {
  const expiry = getAccessTokenExpiry();
  if (!expiry) return true;
  return Date.now() >= expiry - REFRESH_BUFFER_MS;
}

export function notifyAuthChange(eventType: "login" | "logout" = "login"): void {
  if (typeof window === "undefined") return;

  window.dispatchEvent(new CustomEvent("auth-changed", { detail: { type: eventType } }));

  try {
    const channel = new BroadcastChannel(AUTH_CHANNEL_NAME);
    channel.postMessage({ type: eventType });
    channel.close();
  } catch {
    // BroadcastChannel is not available in every environment.
  }
}

export function persistAccessToken(accessToken: string): void {
  accessTokenMemory = accessToken;
  accessTokenExpiryMemory = parseJwtExpiry(accessToken) ?? 0;
  notifyAuthChange("login");
}

export function clearTokens(): void {
  accessTokenMemory = null;
  accessTokenExpiryMemory = 0;
  notifyAuthChange("logout");
}

export function hasStoredSession(): boolean {
  return Boolean(getStoredAccessToken());
}

export function subscribeAuthChanges(listener: () => void): () => void {
  if (typeof window === "undefined") {
    return () => undefined;
  }

  const onAuthChanged = () => listener();

  window.addEventListener("auth-changed", onAuthChanged);

  let channel: BroadcastChannel | null = null;
  try {
    channel = new BroadcastChannel(AUTH_CHANNEL_NAME);
    channel.onmessage = (event) => {
      if (event.data?.type === "logout") {
        accessTokenMemory = null;
        accessTokenExpiryMemory = 0;
      }
      listener();
    };
  } catch {
    channel = null;
  }

  return () => {
    window.removeEventListener("auth-changed", onAuthChanged);
    channel?.close();
  };
}
