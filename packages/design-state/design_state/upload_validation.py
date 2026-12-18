import os

def validate_upload_format(filename: str) -> str:
    """
    Validates the file format based on its extension.
    Returns one of: 'step', 'stl', 'dxf', 'pdf', 'image', 'csv', 'gerber_zip'.
    Raises ValueError for unsupported file extensions.
    """
    if not filename:
        raise ValueError("Filename cannot be empty")
        
    _, ext = os.path.splitext(filename)
    ext = ext.lower()
    
    if ext in ('.step', '.stp'):
        return 'step'
    elif ext == '.stl':
        return 'stl'
    elif ext == '.dxf':
        return 'dxf'
    elif ext == '.pdf':
        return 'pdf'
    elif ext in ('.png', '.jpg', '.jpeg', '.gif', '.bmp', '.tiff', '.webp'):
        return 'image'
    elif ext == '.csv':
        return 'csv'
    elif ext == '.zip':
        return 'gerber_zip'
    else:
        raise ValueError(f"Unsupported file extension: {ext}")
