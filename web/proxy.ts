import { clerkMiddleware, createRouteMatcher } from "@clerk/nextjs/server";
import { NextResponse, type NextFetchEvent, type NextRequest } from "next/server";
import { TEST_AUTH_COOKIE, authMode } from "@/lib/auth/guard";

// Routes in app/(app). Add new top-level (app) segments here.
const isProtected = createRouteMatcher(["/settings(.*)", "/upload(.*)", "/reports(.*)", "/dashboard(.*)"]);

const clerk = clerkMiddleware(async (auth, req) => {
  if (isProtected(req)) await auth.protect();
});

function toSignIn(req: NextRequest) {
  const url = new URL("/sign-in", req.url);
  url.searchParams.set("redirect_url", `${req.nextUrl.pathname}${req.nextUrl.search}`);
  return NextResponse.redirect(url);
}

export default function proxy(req: NextRequest, event: NextFetchEvent) {
  switch (authMode()) {
    case "clerk":
      return clerk(req, event);
    case "test":
      if (isProtected(req) && !req.cookies.get(TEST_AUTH_COOKIE)) return toSignIn(req);
      return NextResponse.next();
    case "none":
      return isProtected(req) ? toSignIn(req) : NextResponse.next();
  }
}

export const config = {
  matcher: [
    // Skip Next internals and static files.
    "/((?!_next|[^?]*\\.(?:html?|css|js(?!on)|jpe?g|webp|png|gif|svg|ttf|woff2?|ico|csv|docx?|xlsx?|zip|webmanifest)).*)",
    "/(api|trpc)(.*)",
  ],
};
