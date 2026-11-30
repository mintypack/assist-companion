from companion.cues import MAX_SEGMENT_CHARS, Chunk, Segment, SpeechChunker

EMOTIONS = ["joy", "sad"]


def run(deltas, emotions=EMOTIONS):
    chunker = SpeechChunker(emotions)
    text = ""
    segments: list[Segment] = []
    chunks: list[Chunk] = [chunker.feed(delta) for delta in deltas]
    chunks.append(chunker.finish())
    for chunk in chunks:
        text += chunk.text
        segments.extend(chunk.segments)
    return text, segments


def test_split_tag_across_deltas():
    text, segments = run(["Hi [jo", "y] there. Bye", "."])
    assert text == "Hi there. Bye."
    assert segments == [Segment("Hi there.", "joy", 0), Segment("Bye.", "joy", 0)]


def test_unknown_brackets_pass_through():
    reply = "Item [1] and [TODO] stay."
    text, segments = run([reply])
    assert text == reply
    assert segments == [Segment(reply, "neutral", 0)]


def test_cues_are_case_sensitive():
    text, segments = run(["Fine [Joy] ok."])
    assert text == "Fine [Joy] ok."
    assert segments == [Segment("Fine [Joy] ok.", "neutral", 0)]


def test_unclosed_bracket_flushed():
    chunker = SpeechChunker(EMOTIONS)
    first = chunker.feed("Price is [")
    second = chunker.feed("about")
    assert first.text == "Price is"
    assert second.text == ""
    last = chunker.finish()
    assert last.text == " [about"
    assert last.segments == [Segment("Price is [about", "neutral", 0)]


def test_long_bracket_released():
    chunker = SpeechChunker(EMOTIONS)
    held = chunker.feed("[" + "a" * 23)
    assert held.text == ""
    released = chunker.feed("a")
    assert released.text == "[" + "a" * 24
    assert chunker.feed("a" * 5).text == "a" * 5


def test_bracket_with_invalid_char_restarts_tag():
    text, segments = run(["See [x [joy] done."])
    assert text == "See [x done."
    assert segments == [Segment("See [x done.", "joy", 0)]


def test_card_cue_counts():
    text, segments = run(["Here it is [card]. And [card] more."])
    assert text == "Here it is. And more."
    assert [s.cards for s in segments] == [1, 1]
    assert [s.text for s in segments] == ["Here it is.", "And more."]


def test_cue_only_reply():
    text, segments = run(["[joy]"])
    assert text == ""
    assert segments == []
    text, segments = run(["[card]"])
    assert text == ""
    assert segments == [Segment("", "neutral", 1)]


def test_card_only_text_merges_into_next_segment():
    _, segments = run(["[card]", " Here you go. Done."])
    assert segments == [Segment("Here you go.", "neutral", 1), Segment("Done.", "neutral", 0)]


def test_short_sentences_merge():
    _, segments = run(["Okay. Sure. That is done now."])
    assert [s.text for s in segments] == ["Okay.", "Sure. That is done now."]


def test_first_segment_emitted_before_next_delta():
    chunker = SpeechChunker(EMOTIONS)
    chunk = chunker.feed("Okay. Sur")
    assert [s.text for s in chunk.segments] == ["Okay."]


def test_terminator_at_buffer_end_waits():
    chunker = SpeechChunker(EMOTIONS)
    assert chunker.feed("Hello there.").segments == []
    assert [s.text for s in chunker.feed(" Next").segments] == ["Hello there."]


def test_long_sentence_split():
    words = [f"word{i:02d}," for i in range(32)]
    sentence = " ".join(words)[:-1] + "."
    assert len(sentence) > 250
    _, segments = run([sentence])
    assert len(segments) > 1
    assert all(len(s.text) <= MAX_SEGMENT_CHARS for s in segments)
    assert segments[0].text.endswith(",")
    assert segments[0].text == sentence[: len(segments[0].text)]
    assert sentence[len(segments[0].text)] == " "
    assert sentence.find(", ", len(segments[0].text) - 1) > MAX_SEGMENT_CHARS - 10
    assert " ".join(s.text for s in segments) == sentence


def test_long_text_without_spaces_hard_cut():
    _, segments = run(["x" * 450])
    assert [len(s.text) for s in segments] == [200, 200, 50]


def test_long_text_streamed_by_character_matches_single_delta():
    sentence = ("alpha beta gamma, " * 20).strip() + "."
    whole = run([sentence])
    streamed = run(list(sentence))
    assert whole == streamed


def test_newline_ends_sentence():
    _, segments = run(["First line\nSecond line here"])
    assert [s.text for s in segments] == ["First line", "Second line here"]


def test_decimal_does_not_split():
    _, segments = run(["It is 3.5 degrees. Nice."])
    assert [s.text for s in segments] == ["It is 3.5 degrees.", "Nice."]


def test_no_final_punctuation():
    _, segments = run(["Sure thing"])
    assert segments == [Segment("Sure thing", "neutral", 0)]


def test_whitespace_collapsed_in_segments_only():
    text, segments = run(["Hello   there \t friend.  Bye"])
    assert text == "Hello   there \t friend.  Bye"
    assert segments[0].text == "Hello there friend."


def test_emotion_carries():
    _, segments = run(["[joy] Great. Next one."])
    assert [s.emotion for s in segments] == ["joy", "joy"]
    _, segments = run(["A. [sad] B is here."])
    assert [(s.text, s.emotion) for s in segments] == [("A.", "neutral"), ("B is here.", "sad")]


def test_last_emotion_in_segment_wins():
    _, segments = run(["[joy] Mixed [sad] feelings here."])
    assert segments == [Segment("Mixed feelings here.", "sad", 0)]


def test_cue_removes_one_adjacent_space():
    assert run(["[joy] Hi."]) == ("Hi.", [Segment("Hi.", "joy", 0)])
    assert run(["Great [joy] news."]) == ("Great news.", [Segment("Great news.", "joy", 0)])
    assert run(["Here [card]."]) == ("Here.", [Segment("Here.", "neutral", 1)])
    assert run(["Here it is [card]"]) == ("Here it is", [Segment("Here it is", "neutral", 1)])


def test_cue_spacing_across_deltas():
    for deltas in (["Here ", "[card]", "."], ["Here [ca", "rd", "]", "."], ["Here [card", "]."]):
        assert run(deltas) == ("Here.", [Segment("Here.", "neutral", 1)])
    assert run(["Great ", "[joy]", " news."])[0] == "Great news."
    assert run(["[joy]", " Hi."])[0] == "Hi."


def test_cue_spacing_streamed_by_character_matches_single_delta():
    reply = "Sure [joy] thing, here [card]. And [sad] more [card]!"
    assert run(list(reply)) == run([reply])
