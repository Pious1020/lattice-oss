def generate_title_block(project_name: str, revision: str, author: str) -> dict:
    if not project_name:
        raise ValueError("project_name cannot be empty")
    if not author:
        raise ValueError("author cannot be empty")
    if len(revision) != 1 or not revision.isupper() or not ('A' <= revision <= 'Z'):
        raise ValueError("revision must be a single uppercase letter A-Z")
    
    return {
        "project_name": project_name,
        "revision": revision,
        "author": author
    }
