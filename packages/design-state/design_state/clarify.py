def plan_clarifications(brief: dict) -> list[dict]:
    required_fields = ['pcb_size_mm', 'component_height_mm', 'connector_type']
    clarifications = []
    
    for field in required_fields:
        if field not in brief or brief[field] is None:
            blocking = (field == 'pcb_size_mm')
            if field == 'pcb_size_mm':
                question = "What is the PCB size in mm?"
            elif field == 'component_height_mm':
                question = "What is the maximum component height in mm?"
            else:
                question = "What is the connector type?"
                
            clarifications.append({
                'id': f"clq-{field}",
                'question': question,
                'field': field,
                'blocking': blocking
            })
            
    return clarifications
