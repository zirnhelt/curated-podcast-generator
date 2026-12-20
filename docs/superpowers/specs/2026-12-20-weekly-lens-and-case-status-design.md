# Weekly anchor: a lens for the deep dives, a status beat for the case

**Status:** implemented 2026-12-20, live from 2026-W52. The producer's call, picking options 2 and 5.

## Why

The running case (W50–W51) gave the week an audible thread, but made one thing do two jobs: be the week's
spine *and* be a news item. When a day's material could not reach the case, the "one sourced line" fallback
bolted it on anyway. On 2026-12-20 (Science & Wonder, W51) the deep dive opened:

> As of December 14th, My Cariboo Now reported that the federal Minister of National Revenue called the
> indefinite closure of the Quesnel pulp mill difficult. That's all today's sources give on the Quesnel pulp
> mill halt and community transition request. Now the telescope.

The abstract question pool (W33–W48) had the opposite failure: seminar dichotomies grafted onto unrelated
stories. The producer wants framing that is abstract but grounded.

## Design

Split the two jobs.

**The lens** is the week's spine. It is a way of looking, not a topic: "Who keeps it running?", "What breaks
first?", "How do we know?". Each lens has a one-sentence gloss that says what a grounded answer looks like.
Every deep dive that week asks it of its own sourced material. A lens fits almost any story, which is why it
doesn't force: the telescope answers "who keeps it running?" from its own sources, with no bridge to a mill.

- Twelve seeded lenses in `config/weekly_anchors.json` → `lenses`. No LLM generation.
- `lens_for_week(d)` is a pure function of the ISO week (weeks since `LENS_EPOCH`, modulo the pool), like the
  super-cycle focus: no state, no API call, identical on re-runs, and it never repeats before the pool is used up.
- `lens_block` goes to the storyboard and the script prompt. It is asked once, in the hosts' words, never
  labelled. A day whose material gives it nothing leaves it out. It never pulls in another story.
- The storyboard's week-so-far groups days by lens id (recorded in citations as `episode.lens`).

**The running case** stays as it was (picked, pinned, refreshed, no-repeat) but leaves the deep dive. It airs
as a two-or-three-sentence dated status beat in the News Roundup, right after the CLOSE TO HOME stories, and
only on a day with coverage the show has not aired yet.

- `status_aired` on the week's record maps air date to URLs. `unaired_sources` excludes URLs aired on
  *earlier* dates, so a same-day re-run of the script stage gets the same beat.
- `format_case_status_for_prompt` renders nothing when nothing is new. It names at most `STATUS_MAX_SOURCES`
  (2), newest first. On the first mention of the week it adds the premise as background and a clause saying the
  show is keeping an eye on it.
- `record_case_status` (segment `script/persist-case-status`) marks the offered sources aired when the final
  script names the case. It also marks any of today's stories that are about the case (`_matches_case`, the
  refresh's subject match), so tomorrow's beat doesn't repeat today's roundup.
- If a roundup story is itself about the case, the status folds into that story.
- The case no longer breaks deep-dive ties (`anchor_question` is no longer passed to the picker).

## Removed

The per-weekday framings call (`generate_framings`, prompt `weekly_anchor.framings`). Framings were written on
Monday without the day's articles, which is how a theme got stretched to the case. One Sonnet call a week saved.

## Cost

Lens: zero calls, about 120 input tokens a day across the storyboard and script. Status beat: about 150 input
tokens on days it is offered, nothing otherwise. Net change is lower than before (framings gone).

## Not done (deliberately)

- The RSS line and `# Anchor:` header still name the case every day of the week, not just the days the beat
  aired. The lens is not in the show notes.
- The five-word cap on a case's on-air name is only a prompt instruction. W51's case ran at nine words and
  W52's pending case ("The Williams Lake airport fuel upgrade funding bid") is eight.
