def transition_assumption(assumption: dict, new_status: str) -> dict:
    """
    Transition an assumption's status to a new status.
    
    Valid statuses: 'unconfirmed', 'confirmed', 'rejected', 'superseded'.
    Raises ValueError for invalid statuses or invalid transitions.
    """
    valid_statuses = {'unconfirmed', 'confirmed', 'rejected', 'superseded'}
    
    if 'status' not in assumption:
        raise ValueError("Assumption must have a 'status' field.")
        
    current_status = assumption['status']
    if current_status not in valid_statuses:
        raise ValueError(f"Invalid current status: {current_status}")
        
    if new_status not in valid_statuses:
        raise ValueError(f"Invalid new status: {new_status}")
        
    if current_status == new_status:
        return assumption
        
    # Define the allowed state transitions
    allowed_transitions = {
        'unconfirmed': {'confirmed', 'rejected'},
        'confirmed': {'unconfirmed', 'rejected', 'superseded'},
        'rejected': {'unconfirmed'},
        'superseded': set(),  # Terminal state
    }
    
    if new_status not in allowed_transitions[current_status]:
        raise ValueError(f"Cannot transition assumption from '{current_status}' to '{new_status}'")
        
    assumption['status'] = new_status
    return assumption
