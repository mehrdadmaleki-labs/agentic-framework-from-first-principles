from planner import TaskPlan, validate_plan

def check(message, op, x, y):
    try:
        plan = TaskPlan(op=op, x=x, y=y)
        result = validate_plan(message, plan)
        print("ACCEPTED:", result.model_dump())
    except ValueError as e:
        print("REJECTED:", e)


check("Add 3 and 5", "ADD", 3, 5)
check("Add 3 and 5", "ADD", 3, 8)
check("Divide 15 by 0", "DIVISION", 15, 0)
check("Subtract 5 from 12", "SUBTRACT", 12, 5)