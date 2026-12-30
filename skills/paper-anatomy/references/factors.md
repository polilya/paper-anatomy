# Comparison factors — found in the papers, never assumed

Two papers report the same quantity and the numbers differ. Sometimes the solution is better; often the numbers were
obtained under different circumstances. A **comparison factor** is a circumstance that must agree before two numbers are
compared. Which factors matter depends entirely on the topic, so the skill has **no built-in ones**: `domain.yaml → factors`
starts empty and is filled from the user's papers. Never carry a factor over from another field or from an example here.

## How to find them
1. Take the quantities the user wants to compare (`scope.in_focus`). For each, read in the papers **under what circumstances**
   it was measured (methods, captions, table headers) and list them side by side.
2. Keep a circumstance only if all three hold:
   - it takes **at least two values across these papers** (everybody did the same → not a factor);
   - it plausibly **changes the number** (the authors say so, or a paper measured both);
   - it is **stated in most papers** (otherwise the plots turn grey; note it as a gap instead).
3. Usually 1–3 factors per base. None is a valid answer: the plots then use one colour.
4. Name factor and values with the words of the papers. A continuous one (a size, a rate, a load) gets `bins`
   at borders that split these papers sensibly.
5. Show it to the user in one message: factor · values · which papers have which · which quantity it changes. Ask, then write.

```yaml
factors:                      # shape only; the names come from the papers
  <factor>:
    values: {<value A>: [words that reveal it in `condition`], <value B>: [...]}
    quantities: [<quantity>]  # optional: only for these quantities; also gives it priority there
  <numeric factor>: {bins: [2, 4], unit: mm}       # → "< 2 mm", "2–4 mm", "≥ 4 mm"
```
What this gives in different topics (illustrations, not a list to choose from): steering a catheter — test setting, vessel
model, outer diameter; swelling gels — hydration; cell models — days in culture; a constitutive model — strain rate.

## On the cards
`metrics: - {quantity: …, value: …, sample: "<specimen>", factors: {<factor>: <value>}, condition: "<as written>", page: p5}`
Only what the paper states; not stated → leave the factor out. A numeric factor takes the number itself (`{diameter: 3}`).
Without `factors` the engine reads `condition` and accepts a value only if exactly one matches.

## When new papers arrive
`kb.py check` ends with suggestions computed from the cards:
- `FACTOR?` — one solution spans a wide range and no factor separates most of the values; the conditions found are listed. Look for what differs between them.
- `NEW-VOCAB factor` / `value of factor` — a card uses a factor or value that is not in `domain.yaml`.
- `PAIR?` — two quantities often reported together → candidate for `plot_pairs`.
- `UNUSED` — quantities or factors no card uses (left from a template, or a wrong guess) → propose to remove them.
After a batch turn these into **one** short proposal and wait. When a factor is added, fill it on the existing cards from the
cached text (`kb.py peek <ID> grep:`); say how many cards first. If the user's topic shifts, repeat the search from the start.
