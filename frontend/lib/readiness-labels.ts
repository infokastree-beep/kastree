/** Plain-English readiness lines. The check codes stay behind Details. */

export type ReadinessLabelSection = {
  id: string;
  label: string;
  state: "blocker" | "needs input" | "complete";
  blocker_codes: readonly string[];
};

export function thingsToFill(count: number): string {
  if (count === 1) {
    return "1 thing to fill in";
  }
  return `${count} things to fill in`;
}

export function readinessPlainLine(section: ReadinessLabelSection): string {
  if (section.state === "complete") {
    return `${section.label}: complete`;
  }
  if (section.blocker_codes.length > 0) {
    return `${section.label}: ${thingsToFill(section.blocker_codes.length)}`;
  }
  if (section.state === "blocker") {
    return `${section.label}: blocker`;
  }
  return `${section.label}: needs input`;
}

export function firstBlocker<T extends { state: string }>(
  sections: readonly T[],
): T | null {
  return sections.find((section) => section.state === "blocker") ?? null;
}
