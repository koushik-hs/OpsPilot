const source = document.querySelector("#source");
const player = document.querySelector("#player");
const runList = document.querySelector("#runs");
const back = document.querySelector("#back");
const next = document.querySelector("#next");
const play = document.querySelector("#play");
const recordingUrl = new URL("./runs.json", document.currentScript.src);

if (location.pathname === "/replay" || location.pathname.startsWith("/replay/")) {
  document.querySelector("#console-link").hidden = false;
}

let runs = [];
let selected = 0;
let step = 0;
let timer = null;

function showStep() {
  const run = runs[selected];
  const event = run.events[step];
  document.querySelector("#run-title").textContent = run.title;
  const outcome = document.querySelector("#outcome");
  outcome.textContent = run.status;
  outcome.classList.toggle("resolved", run.status === "Resolved");
  document.querySelector("#event-title").textContent = event.title;
  document.querySelector("#event-summary").textContent = event.summary;
  document.querySelector("#position").textContent = `Step ${step + 1} of ${run.events.length}`;
  const progress = document.querySelector("#progress");
  progress.max = run.events.length;
  progress.value = step + 1;
  const details = document.querySelector("#details");
  details.replaceChildren();
  for (const [label, value] of event.details) {
    const term = document.createElement("dt");
    term.textContent = label;
    const description = document.createElement("dd");
    description.textContent = value;
    details.append(term, description);
  }
  back.disabled = step === 0;
  next.disabled = step === run.events.length - 1;
}

function stop() {
  clearInterval(timer);
  timer = null;
  play.textContent = "Play";
}

function select(index) {
  stop();
  selected = index;
  step = 0;
  for (const [position, button] of [...runList.querySelectorAll("button")].entries()) {
    if (index === position) button.setAttribute("aria-current", "true");
    else button.removeAttribute("aria-current");
  }
  showStep();
}

back.addEventListener("click", () => { stop(); step -= 1; showStep(); });
next.addEventListener("click", () => { stop(); step += 1; showStep(); });
play.addEventListener("click", () => {
  if (timer !== null) {
    stop();
    return;
  }
  const last = runs[selected].events.length - 1;
  if (step === last) {
    step = 0;
    showStep();
  }
  if (last === 0) return;
  play.textContent = "Pause";
  timer = setInterval(() => {
    step += 1;
    showStep();
    if (step === last) stop();
  }, 1600);
});

async function load() {
  try {
    const response = await fetch(recordingUrl);
    if (!response.ok) throw new Error();
    const recording = await response.json();
    runs = recording.runs;
    source.textContent = recording.source;
    for (const [index, run] of runs.entries()) {
      const item = document.createElement("li");
      const button = document.createElement("button");
      button.type = "button";
      button.textContent = run.title;
      button.addEventListener("click", () => select(index));
      item.append(button);
      runList.append(item);
    }
    select(0);
    player.hidden = false;
  } catch {
    source.textContent = "Could not load the recorded runs.";
    source.setAttribute("role", "alert");
  }
}

load();
