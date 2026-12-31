// Scores describe the whole interview. Answer excerpts illustrate what to change.
function element(parent, tag, text = "", className = "") {
  const node = document.createElement(tag);
  if (className) node.className = className;
  node.textContent = text;
  parent.append(node);
  return node;
}

function control(parent, text, action, className = "report-link") {
  const button = element(parent, "button", text, className);
  button.type = "button";
  button.addEventListener("click", action);
  return button;
}

function viewTranscript(id) {
  const transcript = document.getElementById("saved-transcript");
  transcript.hidden = false;
  const target = document.getElementById("turn-" + id) || document.getElementById("transcript-title");
  target.focus({ preventScroll: true });
  target.scrollIntoView({ block: "center" });
}

function scorePanel(parent, report, showEvidence) {
  const panel = element(parent, "section", "", "panel score-panel");
  element(panel, "h3", "Overall score");
  const available = Number.isInteger(report.percentage);
  if (available) {
    const ring = element(panel, "div", "", "score-ring");
    ring.style.setProperty("--progress", report.percentage + "%");
    element(ring, "strong", report.percentage + "%");
    element(panel, "p", report.points + " of " + report.possible_points +
      " points across " + report.assessed + " skills", "points");
  } else {
    element(panel, "p", report.overall_eligible ? "Overall score hidden" : "More evidence needed", "points");
    if (!report.overall_eligible) {
      element(panel, "p", "An overall score needs two substantive answers and at least three rated skills.");
    }
  }
  const scale = element(panel, "details", "", "score-help");
  element(scale, "summary", "How scoring works");
  if (available) {
    const values = report.ratings.filter((row) => row.score).map((row) => row.score);
    element(scale, "p", "(" + values.join(" + ") + ") ÷ " + report.possible_points +
      " × 100 = " + report.percentage + "%, rounded to the nearest whole percent.");
  }
  element(scale, "p", "The AI rates each skill once across the interview, from 1 to 4. Every assessed skill counts equally. Open a bar to see the evidence and the next level.");
  element(scale, "p", "The score is based on the transcript and can be affected by transcription errors. It is for practice only.");
  for (const row of report.ratings) {
    const skill = element(panel, "details", "", "skill");
    const heading = element(skill, "summary");
    const label = element(heading, "span", "", "skill-label");
    element(label, "strong", row.criterion);
    element(label, "span", row.score ? row.score + "/4" : "Not assessed");
    if (row.score) {
      const bar = element(heading, "span", "", "skill-track");
      const progress = element(bar, "span");
      progress.style.width = (row.score * 25) + "%";
      if (row.score >= 3) progress.className = "high";
    }
    if (row.score && row.levels?.length) {
      element(skill, "p", "Level " + row.score + " · " + row.levels[row.score - 1]);
    }
    element(skill, "p", row.reason);
    if (row.quote) {
      element(skill, "blockquote", "“" + row.quote + "”");
      showEvidence(row, skill);
    }
    if (row.score && row.score < 4 && row.levels?.length) {
      element(skill, "p", "For " + (row.score + 1) + "/4: " + row.levels[row.score] + ".");
    }
    if (row.suggestion) element(skill, "p", row.suggestion);
  }
}

function exportFeedback(report, answers) {
  const lines = ["Rehearse · " + report.interview_type, "Interview feedback", ""];
  if (report.percentage != null) {
    lines.push("Overall: " + report.percentage + "% (" + report.points + "/" + report.possible_points + ")");
  }
  lines.push("Each skill is rated from 1 to 4. Unassessed skills are excluded.", "");
  for (const row of report.ratings) {
    lines.push(row.criterion + " · " + (row.score ? row.score + "/4" : "Not assessed"), row.reason);
    const answer = answers.find((entry) => entry.id === row.answer_id);
    if (answer) lines.push("Answer " + answer.number + ": “" + row.quote + "”");
    if (row.suggestion) lines.push("Practise: " + row.suggestion);
    lines.push("");
  }
  if (report.rewrite) {
    const source = answers.find((item) => item.id === report.rewrite.answer_id);
    if (source) lines.push("Example for answer " + source.number, report.rewrite.text);
  }
  const link = document.createElement("a");
  link.href = URL.createObjectURL(new Blob([lines.join("\n")], { type: "text/plain;charset=utf-8" }));
  link.download = "Rehearse-feedback.txt";
  link.click();
  setTimeout(() => URL.revokeObjectURL(link.href), 1000);
}

export function renderReport(report, messages, error = "") {
  const body = document.getElementById("report-body");
  const retry = document.getElementById("retry-feedback");
  const coverage = document.getElementById("report-coverage");
  const answers = messages.filter((item) => item.role === "user")
    .map((item, index) => ({ ...item, number: index + 1 }));
  document.getElementById("interview-report").append(retry);
  body.replaceChildren();
  coverage.textContent = "";
  retry.hidden = !error;
  if (error || !report || !report.answer_count) {
    const empty = element(body, "section", "", "panel report-status");
    element(empty, "p", error || (report ? "There are no answers to review." : "Reviewing your answers…"));
    element(empty, "p", report && !error ? "Answer a question in a new interview to get feedback."
      : "Your transcript is saved. You can return here from history.");
    if (error) empty.append(retry);
    control(empty, "View transcript", () => viewTranscript());
    return;
  }
  coverage.textContent = report.interview_type + " · " + report.answer_count +
    (report.answer_count === 1 ? " answer" : " answers");
  const pair = element(body, "div", "", "report-pair");

  function source(row, parent) {
    const answer = answers.find((entry) => entry.id === row.answer_id);
    if (answer) control(parent, "Answer " + answer.number + " ↗", () => viewTranscript(answer.id));
  }
  scorePanel(pair, report, source);
  const coaching = element(pair, "section", "", "panel coaching");
  const rated = report.ratings.filter((row) => row.score !== null);
  const best = [...rated].sort((a, b) => b.score - a.score)[0];
  if (best?.score >= 3) {
    const win = element(coaching, "section", "", "report-win");
    const heading = element(win, "h3", "What you did well");
    source(best, heading);
    element(win, "p", best.reason);
  }

  // Keep the report focused on two edits. The complete rationale for every skill
  // remains accessible through its score bar, including other excerpts from the same turn.
  const changes = rated.filter((row) => row.score < 4).sort((a, b) => a.score - b.score);
  const priorities = new Map();
  for (const row of changes) {
    if (!priorities.has(row.answer_id) && priorities.size < 2) priorities.set(row.answer_id, row);
  }
  if (changes.length) {
    element(coaching, "h3", priorities.size === 1 ? "Answer to improve" : "Answers to improve");
    for (const row of priorities.values()) {
      const answer = answers.find((entry) => entry.id === row.answer_id);
      if (!answer) continue;
      const group = element(coaching, "section", "", "report-change");
      const heading = element(group, "h4", row.criterion);
      source(row, heading);
      element(group, "blockquote", "“" + row.quote + "”");
      const next = element(group, "p");
      element(next, "strong", "What to change: ");
      next.append(row.suggestion);
      const extra = element(group, "details", "", "coaching-detail");
      element(extra, "summary", "Why this matters");
      element(extra, "p", row.reason);
      for (const other of changes.filter((item) => item.answer_id === row.answer_id && item !== row)) {
        element(extra, "strong", other.criterion);
        element(extra, "blockquote", "“" + other.quote + "”");
        element(extra, "p", other.suggestion);
      }
      const example = report.rewrite;
      if (example?.answer_id === row.answer_id && example.criterion === row.criterion) {
        const sample = element(group, "details", "", "sample-rewrite");
        element(sample, "summary", "Show a stronger answer");
        element(sample, "p", example.text);
        element(sample, "small", "Fill in any bracketed details from your own experience.");
      }
    }
  } else {
    element(coaching, "h3", rated.length ? "Practise next" : "More evidence needed");
    element(coaching, "p", rated.length
      ? "Try defending the same decisions under a different constraint."
      : "There was too little verifiable evidence for specific edits. Try explaining one decision and its outcome.");
  }
  const shownRewrite = [...priorities.values()].some((row) =>
    row.answer_id === report.rewrite?.answer_id && row.criterion === report.rewrite?.criterion
  );
  if (report.rewrite && !shownRewrite &&
      answers.some((entry) => entry.id === report.rewrite.answer_id)) {
    const sample = element(coaching, "details", "", "sample-rewrite");
    const answer = answers.find((item) => item.id === report.rewrite.answer_id);
    element(sample, "summary", "Suggested wording for answer " + answer.number);
    element(sample, "p", report.rewrite.text);
    element(sample, "small", "Replace any bracketed details with facts from your experience.");
  }
  const actions = element(body, "div", "", "report-actions");
  control(actions, "View transcript", () => viewTranscript(), "settings-button");
  control(actions, "Download report", () => exportFeedback(report, answers), "settings-button");
  control(actions, "New interview", () => document.getElementById("new-conversation").click(),
    "settings-button primary");
}
