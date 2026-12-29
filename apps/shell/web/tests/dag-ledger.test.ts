import { test } from "node:test";
import assert from "node:assert/strict";

import {
  deriveDagRevisionRows,
  parseDagFragments,
} from "../src/views/view-model.ts";

test("deriveDagRevisionRows：owner/front/tickets/conflicts", () => {
  const rows = deriveDagRevisionRows({
    revisions: [
      { revision_id: "r1", seq: 1, owner: "conversation-1.jsonl",
        front: true, tickets: ["T-1"], reason: "initial",
        conflict_edges: [{ a: "F-1", b: "F-2", paths: ["a.py"] }],
        fragments: [], created_at: 1, task_id: "fp", supersedes: null,
        handoff_from: "" },
      { revision_id: "r2", seq: 2, owner: "conversation-1.jsonl",
        front: false, tickets: [], reason: "ui_replan",
        conflict_edges: [], fragments: [], created_at: 2, task_id: "fp",
        supersedes: "r1", handoff_from: "" },
    ],
  });
  assert.equal(rows.length, 2);
  assert.equal(rows[0]?.front, true);
  assert.equal(rows[0]?.tickets, "T-1");
  assert.equal(rows[0]?.conflicts, 1);
  assert.equal(rows[1]?.reason, "ui_replan");
});

test("parseDagFragments：JSON 数组校验", () => {
  assert.equal(parseDagFragments("[{\"fragment_id\":\"F-1\"}]").ok, true);
  const bad = parseDagFragments("{}");
  assert.equal(bad.ok, false);
  assert.match(bad.error ?? "", /数组/);
  const broken = parseDagFragments("{bad");
  assert.equal(broken.ok, false);
  const missing = parseDagFragments("[{\"domain\":\"execute\"}]");
  assert.equal(missing.ok, false);
  assert.match(missing.error ?? "", /fragment_id/);
});
