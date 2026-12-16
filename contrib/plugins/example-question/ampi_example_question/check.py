"""The image check: your question about the camera image, answered by AMPI's AI.

AMPI creates the class with a narrow context for every check and awaits ``check(data, mime)``:

- ``ctx.cfg`` holds the general image check settings and this block's section ``vision.example-question``,
- ``ctx.language`` is AMPI's language, e.g. "de",
- ``await ctx.ask_image(prompt, data, mime)`` asks AMPI's active AI providers about the image and returns the
  answer's text. It needs the permission "ai" in plugin.json.

The result uses the shape of the built-in AI check: visible, failure, confidence and reason.
"""

DEFAULT_QUESTION = "Has the print come loose from the bed, or is filament piling up like spaghetti?"
LANGUAGES = {"de": "German", "en": "English"}
INSTRUCTIONS = (
    "You look at one camera image of a running 3D print and answer one question about it. Start your answer with "
    "exactly one word: FAILURE if the answer means the print has failed, OK if it has not, NOTVISIBLE if the print "
    "cannot be seen. Then give a short reason in {language}.\n\nQuestion: {question}"
)


class Question:
    def __init__(self, ctx):
        self.ctx = ctx

    async def check(self, data: bytes, mime: str) -> dict:
        own = self.ctx.cfg.get("example-question") or {}
        question = str(own.get("question") or "").strip() or DEFAULT_QUESTION
        prompt = INSTRUCTIONS.format(language=LANGUAGES.get(self.ctx.language, "English"), question=question)
        answer = (await self.ctx.ask_image(prompt, data, mime)).strip()
        word, _, reason = answer.partition(" ")
        word = word.strip(".:,!").upper()
        if word not in ("FAILURE", "OK", "NOTVISIBLE"):
            raise ValueError(f"The AI did not answer with FAILURE, OK or NOTVISIBLE: {answer[:120]}")
        return {"visible": word != "NOTVISIBLE", "failure": word == "FAILURE",
                "confidence": 0.8, "reason": reason.strip(" .:-") or answer}
