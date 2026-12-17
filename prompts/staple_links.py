"""Prompt for deciding whether a kitchen item counts toward an always-stocked staple.

The model only picks an index from a shortlist that code chose, or -1. Before
changing the wording or the model, run ``scripts/score_staple_links.py``: the
wrong-link column is the one that matters.
"""

STAPLE_LINK_PROMPT = """You match kitchen items. A household keeps these products always stocked:
{candidates}

New item in the kitchen: "{item}"

Which ONE listed product is the new item the same product as? "Same product" means the person could use one in place of the other without changing the meal. A different flavor, brand or size is still the same product. These are NOT the same product: a different food that shares a word (tortilla chips are not tortillas), canned versus fresh or cooked meat, raw versus cooked, frozen versus fresh, an ingredient versus a dish made from it, milk versus yogurt. Most items match nothing on the list.

Reply with JSON only: {{"choice_index": <number from the list, or -1 if none>, "confidence": <0.0 to 1.0>}}"""
