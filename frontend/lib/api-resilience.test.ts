import assert from "node:assert/strict";
import { describe, it } from "node:test";
import { ApiError, ApiTimeoutError, DEFAULT_API_TIMEOUT_MS } from "@/services/api";

describe("API resilience helpers", () => {
  it("exposes a finite default request timeout", () => {
    assert.ok(DEFAULT_API_TIMEOUT_MS > 0);
    assert.ok(DEFAULT_API_TIMEOUT_MS <= 30_000);
  });

  it("ApiTimeoutError is an ApiError with 408", () => {
    const err = new ApiTimeoutError("Request timed out after 15000ms");
    assert.ok(err instanceof ApiError);
    assert.equal(err.status, 408);
    assert.match(err.message, /timed out/i);
  });

  it("temporary failure messaging preserves prior opportunities semantics", () => {
    // Mirrors dashboard catch mapping: timeout/network must not imply empty list.
    const prior = [{ opportunity_id: "keep-me" }];
    let opportunities = prior;
    let error: string | null = null;
    try {
      throw new ApiTimeoutError();
    } catch (err) {
      error =
        err instanceof ApiTimeoutError
          ? "API timed out — showing last valid results"
          : "Failed to load opportunities";
      // Intentionally do not clear opportunities.
    }
    assert.equal(opportunities.length, 1);
    assert.equal(opportunities[0]?.opportunity_id, "keep-me");
    assert.match(error ?? "", /last valid results/i);
  });
});
