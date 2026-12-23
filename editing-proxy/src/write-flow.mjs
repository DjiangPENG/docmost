export const RESULT_UNKNOWN_MESSAGE =
  "结果未确认：写入可能尚未生效，请先读取页面核对内容，再决定是否重试；禁止盲目重试。";

export function wait(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

export async function withDeadlines(
  upstreamCall,
  {
    upstreamTimeoutMs = 5000,
    totalDeadlineMs = 3000,
    sleep = wait,
  } = {}
) {
  let upstreamTimer;
  let totalTimer;
  let settled = false;
  const timeoutError = (kind) => {
    const error = new Error(kind);
    error.kind = kind;
    return error;
  };
  const upstreamPromise = Promise.resolve().then(() => upstreamCall());
  const guardedUpstream = new Promise((resolve, reject) => {
    upstreamTimer = setTimeout(
      () => reject(timeoutError("upstream_timeout")),
      upstreamTimeoutMs
    );
    upstreamPromise.then(
      (value) => {
        clearTimeout(upstreamTimer);
        resolve(value);
      },
      (error) => {
        clearTimeout(upstreamTimer);
        reject(error);
      }
    );
  });
  const totalPromise = new Promise((_, reject) => {
    totalTimer = setTimeout(
      () => reject(timeoutError("total_deadline_exceeded")),
      Math.min(totalDeadlineMs, upstreamTimeoutMs - 1)
    );
  });
  try {
    const result = await Promise.race([guardedUpstream, totalPromise]);
    settled = true;
    return {
      state: "confirmed",
      result,
      upstreamTimeoutMs,
      totalDeadlineMs,
    };
  } catch (error) {
    settled = true;
    if (error?.kind === "total_deadline_exceeded" || error?.kind === "upstream_timeout") {
      return {
        state: "result_unknown",
        error: RESULT_UNKNOWN_MESSAGE,
        reason: error.kind,
      };
    }
    throw error;
  } finally {
    clearTimeout(upstreamTimer);
    clearTimeout(totalTimer);
    void settled;
    void sleep;
  }
}

export async function pollForContent({
  readPage,
  pageId,
  marker,
  pollIntervalMs = 2000,
  maxWaitMs = 16000,
  sleep = wait,
  now = () => Date.now(),
}) {
  const started = now();
  let attempts = 0;
  while (true) {
    attempts += 1;
    let page;
    try {
      page = await readPage(pageId);
    } catch {
      page = null;
    }
    const content = typeof page?.content === "string" ? page.content : JSON.stringify(page ?? {});
    if (marker && content.includes(marker)) {
      return {
        state: "confirmed",
        attempts,
        elapsedMs: now() - started,
      };
    }
    const elapsed = now() - started;
    if (elapsed >= maxWaitMs) {
      return {
        state: "result_unknown",
        attempts,
        elapsedMs: elapsed,
        error: RESULT_UNKNOWN_MESSAGE,
      };
    }
    await sleep(Math.min(pollIntervalMs, maxWaitMs - elapsed));
  }
}
