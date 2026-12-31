export const SESSION_COOKIE = "chatbot_session";
export const LEGACY_SESSION_COOKIE = "has_session";
export const SESSION_MAX_AGE_SECONDS = 7 * 24 * 60 * 60;

export type SessionPayload = {
  sub: string;
  permissions: string[];
  exp: number;
};

const globalScope = globalThis as typeof globalThis & {
  __chatbotSessionSecret?: string;
  __warnedMissingSessionSecret?: boolean;
};

function getSessionSecret(): string {
  const configured = process.env.SESSION_SECRET?.trim();
  if (configured && configured.length >= 32) {
    return configured;
  }

  if (!globalScope.__chatbotSessionSecret) {
    if (
      process.env.NODE_ENV === "production" &&
      !globalScope.__warnedMissingSessionSecret
    ) {
      globalScope.__warnedMissingSessionSecret = true;
      console.warn(
        "SESSION_SECRET is missing or shorter than 32 characters; using an ephemeral per-process secret."
      );
    }
    const bytes = new Uint8Array(32);
    crypto.getRandomValues(bytes);
    globalScope.__chatbotSessionSecret = Array.from(bytes, (b) =>
      b.toString(16).padStart(2, "0")
    ).join("");
  }

  return globalScope.__chatbotSessionSecret;
}

function toBase64Url(bytes: Uint8Array): string {
  let binary = "";
  for (let i = 0; i < bytes.length; i += 1) {
    binary += String.fromCharCode(bytes[i]);
  }
  return btoa(binary).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/g, "");
}

function fromBase64Url(input: string): Uint8Array | null {
  try {
    const normalized = input.replace(/-/g, "+").replace(/_/g, "/");
    const padded = normalized + "=".repeat((4 - (normalized.length % 4)) % 4);
    const binary = atob(padded);
    const bytes = new Uint8Array(binary.length);
    for (let i = 0; i < binary.length; i += 1) {
      bytes[i] = binary.charCodeAt(i);
    }
    return bytes;
  } catch {
    return null;
  }
}

async function importHmacKey(usage: "sign" | "verify"): Promise<CryptoKey> {
  const encoder = new TextEncoder();
  return crypto.subtle.importKey(
    "raw",
    encoder.encode(getSessionSecret()),
    { name: "HMAC", hash: "SHA-256" },
    false,
    [usage]
  );
}

export async function signSessionToken(payload: SessionPayload): Promise<string> {
  const encoder = new TextEncoder();
  const payloadBytes = encoder.encode(JSON.stringify(payload));
  const payloadB64 = toBase64Url(payloadBytes);
  const key = await importHmacKey("sign");
  const signatureBuffer = await crypto.subtle.sign(
    "HMAC",
    key,
    encoder.encode(payloadB64)
  );
  const sigB64 = toBase64Url(new Uint8Array(signatureBuffer));
  return `${payloadB64}.${sigB64}`;
}

export async function verifySessionToken(
  token: string | undefined
): Promise<SessionPayload | null> {
  if (!token) return null;

  const dotIndex = token.indexOf(".");
  if (dotIndex <= 0 || dotIndex === token.length - 1) return null;

  const payloadB64 = token.slice(0, dotIndex);
  const sigB64 = token.slice(dotIndex + 1);
  const sigBytes = fromBase64Url(sigB64);
  if (!sigBytes) return null;

  try {
    const encoder = new TextEncoder();
    const key = await importHmacKey("verify");
    const signatureCopy = new Uint8Array(sigBytes.length);
    signatureCopy.set(sigBytes);
    const valid = await crypto.subtle.verify(
      "HMAC",
      key,
      signatureCopy.buffer,
      encoder.encode(payloadB64)
    );
    if (!valid) return null;

    const payloadBytes = fromBase64Url(payloadB64);
    if (!payloadBytes) return null;

    const parsed = JSON.parse(new TextDecoder().decode(payloadBytes)) as Partial<SessionPayload>;
    if (
      typeof parsed.sub !== "string" ||
      !Array.isArray(parsed.permissions) ||
      typeof parsed.exp !== "number"
    ) {
      return null;
    }

    if (Date.now() >= parsed.exp) {
      return null;
    }

    return {
      sub: parsed.sub,
      permissions: parsed.permissions.filter((p): p is string => typeof p === "string"),
      exp: parsed.exp,
    };
  } catch {
    return null;
  }
}
