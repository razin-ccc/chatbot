const AUTH_CHANNEL_NAME = "auth";
export const SESSION_COOKIE = "has_session";

const SESSION_MAX_AGE_SECONDS = 7 * 24 * 60 * 60;

export function notifyAuthChange(): void {
  if (typeof window === "undefined") return;

  window.dispatchEvent(new Event("auth-changed"));

  try {
    const channel = new BroadcastChannel(AUTH_CHANNEL_NAME);
    channel.postMessage({ type: "auth-changed" });
    channel.close();
  } catch {
    // BroadcastChannel is not available in every environment.
  }
}

export function setFrontendSessionCookie(): void {
  if (typeof document === "undefined") return;

  const secure = window.location.protocol === "https:" ? "; secure" : "";
  document.cookie = `${SESSION_COOKIE}=1; path=/; max-age=${SESSION_MAX_AGE_SECONDS}; samesite=lax${secure}`;
}

export function clearFrontendSessionCookie(): void {
  if (typeof document === "undefined") return;

  const secure = window.location.protocol === "https:" ? "; secure" : "";
  document.cookie = `${SESSION_COOKIE}=; path=/; max-age=0; samesite=lax${secure}`;
}

/**
 * The access token is now an httpOnly cookie set by the backend, so client code
 * never reads or writes it. This only records the session flag and notifies
 * tabs that auth state changed.
 */
export function persistAccessToken(_accessToken: string): void {
  setFrontendSessionCookie();
  notifyAuthChange();
}

export function clearTokens(): void {
  clearFrontendSessionCookie();
  notifyAuthChange();
}

export function getStoredAccessToken(): string | null {
  // httpOnly cookie: not readable from JavaScript.
  return null;
}

export function getAccessTokenExpiry(): number {
  return 0;
}

export function isAccessTokenExpiringSoon(): boolean {
  // Expiry is tracked by the httpOnly cookie; rely on 401-driven refresh instead.
  return false;
}

export function hasStoredSession(): boolean {
  return false;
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
    channel.onmessage = () => listener();
  } catch {
    channel = null;
  }

  return () => {
    window.removeEventListener("auth-changed", onAuthChanged);
    channel?.close();
  };
}
