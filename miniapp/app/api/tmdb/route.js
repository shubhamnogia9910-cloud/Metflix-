import { handleOp } from "../../../lib/tmdb";

// Public TMDB data only (no user data). Answers are cached in Next's shared Data Cache (see lib/tmdb.js)
// and Vercel's CDN keeps each response for `s-maxage` seconds, so TMDB is rarely called, however many users there are.
export const dynamic = "force-dynamic";

export async function GET(request) {
  const params = Object.fromEntries(new URL(request.url).searchParams);
  const { status, body, ttl } = await handleOp(params);
  return Response.json(body, {
    status,
    headers: {
      "Cache-Control": status === 200 ? `public, s-maxage=${ttl}, stale-while-revalidate=${ttl * 4}` : "no-store",
    },
  });
}
