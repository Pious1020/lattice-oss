import difflib

def resolve_component_match(component_name: str, library_keys: list[str]) -> str:
    """
    Resolves the component match policy.
    
    Rules:
    - exact case-insensitive match -> 'exact_library_match'
    - starts with 'custom_' -> 'supplied_geometry'
    - close fuzzy match -> 'candidate'
    - else -> 'ask_user'
    """
    if component_name.lower().startswith("custom_"):
        return "supplied_geometry"

    # Exact case-insensitive match
    lower_keys = [k.lower() for k in library_keys]
    if component_name.lower() in lower_keys:
        return "exact_library_match"

    # Close fuzzy match (using difflib.get_close_matches)
    # get_close_matches is case-sensitive by default, so let's check both case-insensitive or case-sensitive close match,
    # or just use standard difflib.get_close_matches.
    # Let's perform a case-insensitive fuzzy match check.
    matches = difflib.get_close_matches(component_name.lower(), lower_keys, n=1, cutoff=0.6)
    if matches:
        return "candidate"

    return "ask_user"
