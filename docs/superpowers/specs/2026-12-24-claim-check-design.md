# Claim check: every on-air claim against its source

Approved by the producer 2026-12-24 (design as stated in chat, with a separate claim score).

**Why.** Fewer wrong claims on air. Source fidelity is the weakest grade (3 on 13 of 20 nights,
4 on 7), but the grader reads only the script, so it scores how attributed a claim sounds, not
whether the source says it. The fact-check pass covers the deep dive plus three roundup
exceptions, and saw titles and 300-character summaries where the writer saw up to 1,200
characters of each story.

**Goals**
1. Kagi Extract reads every roundup story's page, in parallel. The longer text is kept; a Kagi
   News cluster keeps its multi-outlet body and the page is extra evidence.
2. The polish/fact-check sees the same source text the writer saw.
3. After polish, Python extracts figures, dates, names and quotes from the roundup and deep dive
   and matches each to its story's sources ("53 per cent" equals "53%").
4. One Haiku call reads only the mismatches with the source text: supported, fix or cut. Python
   re-checks every fix. A failure ships the episode and `degrade()`s.
5. A nightly claim score on the review page and beside the grade.

**Non-goals.** No change to the grader, its rubric, `overall`, or the evolution envelope. No check
of the cold open, weather or Community Spotlight. A wrong paraphrase with the right names and
numbers is not caught.

**Must not.** Make the show worse on a bad night: a cut never removes a story's lead sentence,
and more than `CLAIM_CUT_MAX` cuts means the evidence is missing, so none are applied.
Never publish the text of a removed claim: citations and reviews are public.

**Approaches**
- Deterministic match, then one call on mismatches (picked): cheap, and the score is countable.
- A model reads every claim: catches paraphrase errors, but costs more and gives no stable count.
- Widen the polish prompt to the roundup: no new stage, but unmeasured, and that prompt already
  carries most of the pass's rules.
- Measurement: a separate score (picked) keeps the grade series; giving the grader the sources
  would restart it.

**Cost.** Extract up to ~6 cents more a night; the Haiku call under a cent; ~9K more polish input
tokens (about a cent on Sonnet 5.5 batch).
