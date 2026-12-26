"""Spanish BI paraphrase evaluation for hashing retrieval.

Note: ``PARAPHRASES`` in ``embedding_paraphrases.py`` is a small handcrafted
set, not an independently sampled/held-out benchmark; treat its scores as a
regression signal for known phrasings rather than an unbiased evaluation.
"""

from business_analyzer.ai.embeddings import HashingEmbeddingFunction
from business_analyzer.ai.training import (
    get_j3system_training_examples,
    get_phase1_training_examples,
)

from .embedding_paraphrases import PARAPHRASES


def _corpus():
    examples = get_phase1_training_examples() + get_j3system_training_examples()
    questions = list(dict.fromkeys(question for question, _ in examples))
    expected = {target for _, target in PARAPHRASES}
    missing = expected - set(questions)
    assert not missing, f"training corpus is missing {sorted(missing)}"
    return questions


def _dot(left, right):
    return sum(a * b for a, b in zip(left, right))


def _rank(ef, corpus_vectors, corpus, query):
    query_vector = ef([query])[0]
    scored = [
        (_dot(query_vector, vector), index)
        for index, vector in enumerate(corpus_vectors)
    ]
    scored.sort(key=lambda item: (-item[0], item[1]))
    return [corpus[index] for _, index in scored]


def test_self_retrieval_of_all_training_questions():
    corpus = _corpus()
    ef = HashingEmbeddingFunction()
    vectors = ef(corpus)
    failures = [
        question
        for question in corpus
        if _rank(ef, vectors, corpus, question)[0] != question
    ]
    assert not failures, f"self-retrieval misses: {failures}"


def test_held_out_paraphrase_retrieval():
    corpus = _corpus()
    ef = HashingEmbeddingFunction()
    vectors = ef(corpus)
    top1 = 0
    top3 = 0
    misses = []
    for paraphrase, expected in PARAPHRASES:
        ranked = _rank(ef, vectors, corpus, paraphrase)
        if ranked[0] == expected:
            top1 += 1
        else:
            misses.append((paraphrase, expected, ranked[:3]))
        if expected in ranked[:3]:
            top3 += 1
    total = len(PARAPHRASES)
    assert top1 >= int(total * 0.90), f"top1={top1}/{total} misses={misses}"
    assert top3 >= int(total * 0.95), f"top3={top3}/{total} misses={misses}"

    reported = _rank(ef, vectors, corpus, "cuanto vendimos ayer")
    assert reported[0] == "Ventas de los últimos 30 días"
