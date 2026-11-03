def generate_reply(message, history=None):
    """Return the assistant's reply to ``message``.

    Placeholder until the RAG pipeline lands. Swap the body for retrieval +
    generation; keep the return shape so the view and frontend don't change.
    """
    return {
        'reply': (
            "I'm not connected to the knowledge base yet, so I can't answer "
            f'"{message}" properly. Once retrieval is wired up, answers will '
            'appear here with their sources.'
        ),
        'sources': [],
    }
