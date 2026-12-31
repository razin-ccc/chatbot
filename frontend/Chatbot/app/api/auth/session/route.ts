import { NextResponse } from "next/server";
import type { NextRequest } from "next/server";
import {
  LEGACY_SESSION_COOKIE,
  SESSION_COOKIE,
  SESSION_MAX_AGE_SECONDS,
  signSessionToken,
} from "@/lib/auth/session";

const INTERNAL_API_BASE = (
  process.env.INTERNAL_API_URL ??
  process.env.NEXT_PUBLIC_API_URL ??
  "http://localhost:8000"
).replace(/\/$/, "");

function isSecureRequest(request: NextRequest): boolean {
  const proto = request.headers.get("x-forwarded-proto") ?? request.nextUrl.protocol;
  return proto.startsWith("https") || process.env.NODE_ENV === "production";
}

function clearCookies(response: NextResponse, secure: boolean): void {
  response.cookies.set(SESSION_COOKIE, "", {
    httpOnly: true,
    sameSite: "lax",
    secure,
    path: "/",
    maxAge: 0,
  });
  response.cookies.set(LEGACY_SESSION_COOKIE, "", {
    httpOnly: false,
    sameSite: "lax",
    secure,
    path: "/",
    maxAge: 0,
  });
}

export async function POST(request: NextRequest) {
  const authHeader = request.headers.get("authorization");
  const secure = isSecureRequest(request);

  if (!authHeader || !authHeader.startsWith("Bearer ")) {
    const res = NextResponse.json({ error: "Missing bearer token" }, { status: 401 });
    clearCookies(res, secure);
    return res;
  }

  try {
    const meResponse = await fetch(`${INTERNAL_API_BASE}/auth/me`, {
      method: "GET",
      headers: { Authorization: authHeader },
      cache: "no-store",
    });

    if (!meResponse.ok) {
      const res = NextResponse.json({ error: "Invalid session" }, { status: 401 });
      clearCookies(res, secure);
      return res;
    }

    const me = (await meResponse.json()) as {
      id: string;
      permissions?: string[];
    };

    const signed = await signSessionToken({
      sub: String(me.id),
      permissions: Array.isArray(me.permissions) ? me.permissions : [],
      exp: Date.now() + SESSION_MAX_AGE_SECONDS * 1000,
    });

    const response = NextResponse.json({ ok: true });
    response.cookies.set(SESSION_COOKIE, signed, {
      httpOnly: true,
      sameSite: "lax",
      secure,
      path: "/",
      maxAge: SESSION_MAX_AGE_SECONDS,
    });
    response.cookies.set(LEGACY_SESSION_COOKIE, "", {
      path: "/",
      maxAge: 0,
    });
    return response;
  } catch {
    return NextResponse.json(
      { error: "Unable to verify session with backend" },
      { status: 503 }
    );
  }
}

export async function DELETE(request: NextRequest) {
  const secure = isSecureRequest(request);
  const response = NextResponse.json({ ok: true });
  clearCookies(response, secure);
  return response;
}
