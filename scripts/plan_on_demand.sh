#!/bin/zsh
# plan_on_demand.sh — generate a workout on demand from a Telegram request and send
# it to the athlete. Invoked (detached) by telegram_ingest.py when the user texts
# something like "plan me a leg day" or "generate tomorrow's push workout".
# Takes the raw request text as $1. Runs headless Claude, renders HTML, pushes to
# HEVY, and Telegrams the result.

export PATH="/opt/homebrew/bin:$HOME/.local/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
SKILL_DIR="$HOME/.claude/skills/fitness-copilot"
LOG="$SKILL_DIR/profile/ondemand.log"
WORKDIR="$HOME/claude/fitness-copilot"
[ -d "$WORKDIR" ] || WORKDIR="$HOME"

# Note: "$REQUEST" is only ever used quoted; the shell does not re-evaluate the
# value of a variable, so request text containing $(...) or backticks is inert.
REQUEST="$1"
PROMPT="Use the fitness-copilot skill to plan a workout based on this request from me: \"$REQUEST\". Read my profile, recent training history (activity_log + HEVY), my latest readiness — run \`python3 scripts/health_metrics.py --readiness-check\` FIRST and obey its verdict (STALE: re-run oura_sync.py --days 3, and if still stale program conservatively and say so rather than presenting old readings as current; BACK_OFF: scale down ~30-40%; OK: program normally); never plan off a readiness reading older than 2 days and recent pain/status notes (notes.py --recent 7). Honor the requested focus and/or day. Respect my profile (goals, available time and equipment, and any injuries/health constraints noted there) and apply progressive overload. HARD TIME CAP: run \`python3 scripts/build_workout.py --cap\` and set duration_min at or under the max it prints (the renderer REFUSES anything longer); cut volume to fit, and when the ceiling is tight keep the compounds and the load while cutting the isolation tail (3-5 supersetted main exercises, 2-3 sets, 30-60 s rest, RIR 1-2, core finisher 4-5 min). End with a 5-8 min spine-safe core finisher (spec field core_finisher) that complements the day's work: anti-movement only (plank, side plank, bird dog, dead bug, suitcase carry, renegade row, plank shoulder tap) — never loaded spinal flexion. NEVER program an exercise whose name contains a \`title_deny\` entry from profile/.equipment.json (currently Pallof, any variant); both the renderer and the HEVY push refuse it. Render the HTML session page and push it to HEVY as a routine. Non-interactive: do not ask questions; proceed with safe, sensible assumptions and note them. End with a one-line summary."

cd "$WORKDIR" 2>/dev/null
{
  echo "================ on-demand plan: $(date) ================"
  echo "request: $REQUEST"
  claude -p "$PROMPT" --permission-mode bypassPermissions --add-dir "$SKILL_DIR"
  if [ -f "$SKILL_DIR/profile/.telegram" ]; then
    python3 "$SKILL_DIR/scripts/notify_telegram.py" --latest \
      --caption "💪 Here's the workout you asked for. Open in HEVY or tap to view." \
      || echo "(telegram send failed)"
  fi
  echo "================ done: $(date) ================"
} >> "$LOG" 2>&1
