"""Construct user messages accepted from every input channel."""


def user_message(text):
    if not isinstance(text, str) or not text.strip() or len(text) > 2000:
        raise ValueError("Enter an instruction of 1 to 2000 characters.")
    return {"role": "user", "content": text}
