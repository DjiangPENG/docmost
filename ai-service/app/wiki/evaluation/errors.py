class EvaluationError(RuntimeError):
    pass


class EvaluationValidationError(EvaluationError):
    def __init__(self, message: str, issues: list[str] | None = None):
        super().__init__(message)
        self.issues = list(issues or [])


class EvaluationBudgetExceeded(EvaluationError):
    pass
