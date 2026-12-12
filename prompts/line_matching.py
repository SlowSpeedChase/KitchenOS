"""Prompt and answer schema for the ingredient line matcher (lib/line_matcher.py).

The model does one job: for each ingredient line the code could not settle, say
which of the offered USDA foods it is and how much the whole line weighs as
eaten. It never states a calorie or a macro — code multiplies the chosen food's
per-100 g values by the grams, after checking both.

Bump ``PROMPT_VERSION`` whenever the wording or schema changes; it is stored
with every saved match so answers from different prompts can be told apart.
"""

PROMPT_VERSION = "2"

#: The cheapest current Claude model: this is constrained picking from a list,
#: run once per recipe, and every answer is validated by code.
MODEL = "claude-haiku-5-5"

BASES_HELP = """\
- "stated": the line itself gives the weight ("6 oz fillet", "(165 g)").
- "converted": a standard unit conversion (1 cup milk, 2 tbsp oil).
- "package": a standard retail package (a 15 oz can, a 1 lb bag of frozen corn).
- "typical": the usual size of a countable thing (one pita, one bunch of kale).
- "guess": the recipe gives no usable amount and you are estimating what a cook would use."""

LINE_MATCH_PROMPT = """You are settling ingredient lines for a recipe nutrition calculator.

Recipe: {title}
Servings: {servings}

Full ingredient list, for context only:
{context}

For EACH numbered line below, answer three things.

1. choice — which candidate food the line is. Answer with the candidate's number
   as a string ("0", "1", ...). Prefer the plain, raw or as-purchased form unless
   the line says cooked, dried, canned or drained. If no candidate is the same
   kind of food, answer "none". If the line adds nothing worth counting (water,
   salt, a bay leaf, a garnish, cooking spray), answer "negligible".
   If the line is not an ingredient at all (a cooking time, a heading), or it
   names a component made from other lines in this same list ("dilly slaw
   (recipe follows)", "the sauce from above"), answer "negligible" too — its
   ingredients are already counted and counting it again would double them.

2. grams — the weight in grams of the WHOLE line (amount times unit), as it ends
   up eaten in the finished recipe:
   - a bone-in cut: the meat only, not the bone;
   - canned beans or vegetables marked drained: the drained solids only;
   - oil for deep frying: only what the food absorbs (roughly a tenth);
   - a marinade or poaching liquid that is discarded: only what clings.
   Use 0 when choice is "none" or "negligible".

3. basis — how you arrived at the weight:
{bases}

Never estimate the size of the package an ingredient is sold in when the recipe
gives no amount: answer with what a cook would actually put in this recipe, and
call it "guess".
{servings_ask}
Lines to settle:
{lines}
"""

SERVINGS_ASK = """
This recipe has no serving count. Also answer "servings": how many adult
main-meal portions the whole recipe makes (for a sauce, dip, drink or baked
goods, how many typical portions). Use the total weight of food as your guide.
"""

ANSWER_SCHEMA = {
    "type": "object",
    "properties": {
        "lines": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "n": {"type": "integer"},
                    "choice": {"type": "string"},
                    "grams": {"type": "number"},
                    "basis": {"type": "string",
                              "enum": ["stated", "converted", "package",
                                       "typical", "guess"]},
                },
                "required": ["n", "choice", "grams", "basis"],
                "additionalProperties": False,
            },
        },
        "servings": {"type": ["integer", "null"]},
    },
    "required": ["lines", "servings"],
    "additionalProperties": False,
}
