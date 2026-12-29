import { test } from "node:test";
import assert from "node:assert/strict";

import {
  applyTaskEvent,
  INITIAL_TASK_STATE,
} from "../src/runtime/services/tasks.ts";

function usageEvent(seq: number, input: number, output: number, cache: number) {
  return {
    seq,
    type: "usage_updated",
    workspace_id: "w",
    run_id: "r",
    data: {
      unit_id: "U-1", domain_id: "execute",
      input, output, cache_read: cache, cache_write: 0,
      reasoning_tokens: 0,
    },
  };
}

test("usage_updated 累计运行中 usage（tokens/calls/CH 最近一次）", () => {
  let state = applyTaskEvent(
    { ...INITIAL_TASK_STATE, workspaceId: "w", runId: "r" },
    usageEvent(1, 100, 10, 60) as never);
  state = applyTaskEvent(state, usageEvent(2, 200, 20, 100) as never);
  assert.deepEqual(state.liveUsage, {
    input: 300, output: 30, cacheRead: 160, cacheWrite: 0,
    calls: 2, latestInput: 200, latestCacheRead: 100,
  });
});

test("task_submitted 重置 liveUsage", () => {
  let state = applyTaskEvent(
    { ...INITIAL_TASK_STATE, workspaceId: "w", runId: "r" },
    usageEvent(1, 100, 10, 60) as never);
  state = applyTaskEvent(state, {
    seq: 2, type: "task_submitted", workspace_id: "w", run_id: "r2",
    data: { task_text: "x", session: "s" },
  } as never);
  assert.equal(state.liveUsage, null);
});
