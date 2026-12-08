import { NextRequest, NextResponse } from "next/server";

/**
 * Google's OAuth redirect target for the Gmail connector.
 *
 * This route used to build a backend URL containing the raw authorization
 * code and hand it to `NextResponse.redirect`, which put the code in the
 * browser's history and in the `Referer` header of whatever loaded next. The
 * exchange now happens server-to-server from this route, and the browser is
 * only ever sent to a clean URL with no `code` in it.
 */

// `secrets.token_urlsafe(32)` is 43 characters; Google's codes are well under
// 2048. Anything longer is not ours and is rejected before any network call.
const MAX_STATE_LENGTH = 128;
const MAX_CODE_LENGTH = 2048;

const RESULT_PATH = "/accounting";

function resultUrl(request: NextRequest, status: "connected" | "error"): URL {
  const url = new URL(RESULT_PATH, request.nextUrl.origin);
  url.searchParams.set("gmail", status);
  return url;
}

export async function GET(request: NextRequest) {
  const { searchParams } = new URL(request.url);
  const code = searchParams.get("code") ?? "";
  const state = searchParams.get("state") ?? "";

  if (
    !code ||
    !state ||
    code.length > MAX_CODE_LENGTH ||
    state.length > MAX_STATE_LENGTH
  ) {
    return NextResponse.redirect(resultUrl(request, "error"));
  }

  const backendUrl =
    process.env.NEXT_PUBLIC_AMOEBA_API_URL ?? "http://localhost:8001";
  const callbackUrl = new URL("/v1/connectors/gmail/oauth/callback", backendUrl);
  callbackUrl.searchParams.set("code", code);
  callbackUrl.searchParams.set("state", state);

  let ok = false;
  try {
    const response = await fetch(callbackUrl, {
      method: "GET",
      cache: "no-store",
      redirect: "manual",
      headers: { Accept: "application/json" },
    });
    ok = response.ok;
    if (!ok) {
      // The body is an RFC 7807 problem document. It stays server-side: the
      // browser gets a status, not the detail of a failed token exchange.
      console.error(
        "Gmail OAuth callback failed",
        response.status,
        await response.text().catch(() => ""),
      );
    }
  } catch (error) {
    console.error("Gmail OAuth callback could not reach the API", error);
  }

  return NextResponse.redirect(resultUrl(request, ok ? "connected" : "error"));
}
