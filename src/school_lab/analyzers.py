from __future__ import annotations

from .analysis import AnalysisContext, AnalysisReport
from .models import Submission


class LineCountAnalyzer:
    name = "line_count"

    def analyze(
        self,
        submission: Submission,
        context: AnalysisContext,
    ) -> AnalysisReport:
        count = len(submission.code.splitlines())
        return AnalysisReport(
            submission_id=submission.submission_id,
            analyzer=self.name,
            metrics=(("line_count", count),),
        )


class TemplateMatchAnalyzer:
    name = "template_match"

    def analyze(
        self,
        submission: Submission,
        context: AnalysisContext,
    ) -> AnalysisReport:
        matched = submission.code == context.assignment.allowed_template
        finding = "template_match" if matched else "template_mismatch"
        return AnalysisReport(
            submission_id=submission.submission_id,
            analyzer=self.name,
            findings=(finding,),
            metrics=(("exact_match", matched),),
        )
