from voice_agent.domain.value_objects.transcript import Transcript


class TurnManager:
    """Accumulates committed STT fragments until endpointing closes the utterance."""

    def __init__(self):
        self.fragments = []

    def accept(self, text, is_final, speech_final):
        combined = " ".join(part for part in (*self.fragments, text) if part)
        if len(combined) > 2000:
            raise ValueError("Utterance exceeded the turn limit.")
        if is_final and text:
            self.fragments.append(text)
        if speech_final:
            self.fragments.clear()
            return Transcript("final", combined)
        return Transcript("partial", combined)
