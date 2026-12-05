import assert from "node:assert/strict";
import test from "node:test";

import { supersededByVersion, supersededLabel } from "./supersede-label.ts";

test("a FINAL with a later version is labelled from the list", () => {
  const rows = [
    { version_number: 1, status: "final" },
    { version_number: 2, status: "draft" },
  ];
  assert.equal(supersededByVersion(rows, rows[0]), 2);
  assert.equal(supersededLabel(2), "Superseded by version 2");
  assert.equal(supersededByVersion(rows, rows[1]), null);
});

test("the latest FINAL has no superseded label", () => {
  const rows = [{ version_number: 1, status: "final" }];
  assert.equal(supersededByVersion(rows, rows[0]), null);
});
