DOCUMENT_PREFIXES = ("docs/", ".claude/rules/")
MARKDOWN_SUFFIX = ".md"
PRODUCT_PREFIX = "src/"


def is_document(path: str) -> bool:
    """A prompt or a skill under src/ is Markdown that the agents read as instructions, so it
    is not a document."""
    if path.startswith(DOCUMENT_PREFIXES):
        return True
    return path.endswith(MARKDOWN_SUFFIX) and not path.startswith(PRODUCT_PREFIX)
