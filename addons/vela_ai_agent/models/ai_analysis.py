"""One question to the AI analyst, and how it was answered (plan 0003 §5)."""
import time
from datetime import datetime
from itertools import groupby

from odoo import api, fields, models
from odoo.addons.vela_analytics.models.analytics_metric import DATASETS, SOURCES
from odoo.exceptions import UserError

from ..services import agent, llm, number_check, voice

MAX_QUESTION = 1000


class VelaAiAnalysis(models.Model):
    _name = "vela.ai.analysis"
    _description = "AI Analysis"
    _order = "create_date desc, id desc"
    _rec_name = "question"

    # Who asked what, on which data
    question = fields.Text(required=True, readonly=True)
    user_id = fields.Many2one("res.users", string="Asked by", required=True, readonly=True,
                              index=True, default=lambda self: self.env.user)
    dataset = fields.Selection(DATASETS, required=True, default="real", readonly=True)

    voice = fields.Boolean("Asked by voice", readonly=True)
    previous_id = fields.Many2one("vela.ai.analysis", "Follow-up of", readonly=True, index="btree_not_null")

    # The result
    state = fields.Selection(
        [("running", "Running"), ("done", "Done"), ("failed", "Failed")],
        required=True, default="running", readonly=True, index=True)
    answer = fields.Text(readonly=True)
    error = fields.Char(readonly=True)

    # The proof: every tool call, and the records the numbers came from
    tool_trace = fields.Json(readonly=True)
    evidence = fields.Json(readonly=True)
    unverified_numbers = fields.Char(readonly=True)

    # A list, but at most one: see the constraint on vela.ai.proposal
    proposal_ids = fields.One2many("vela.ai.proposal", "analysis_id", readonly=True)

    # Origin and freshness of the numbers, copied from _snapshot
    source = fields.Selection(SOURCES, readonly=True)
    stale = fields.Boolean(readonly=True)
    computed_at = fields.Datetime("Numbers computed at", readonly=True)

    # Which LLM answered, and how long it took
    provider = fields.Char(readonly=True)
    model = fields.Char("LLM model", readonly=True)
    duration = fields.Float("Duration (s)", readonly=True)

    @api.model
    def ask(self, question, dataset="real", previous_id=None, spoken=False):
        """Answer one question and keep it with its proof. A failed answer is kept too.
        previous_id: in a conversation, the analysis just before this one."""
        self.browse().check_access("read")
        question = question.strip() if isinstance(question, str) else ""
        if not 0 < len(question) <= MAX_QUESTION or "\x00" in question:
            raise UserError(self.env._("Ask a question of at most %s characters.", MAX_QUESTION))
        if dataset not in dict(DATASETS):
            raise UserError(self.env._("Unknown dataset."))

        previous = self.browse()
        if type(previous_id) is int:    # their own questions only, whatever the browser sends
            previous = self.search([("id", "=", previous_id), ("user_id", "=", self.env.uid),
                                    ("dataset", "=", dataset), ("state", "=", "done")])

        provider, model = llm.config()
        started = time.monotonic()
        # sudo: nobody has create rights on analyses, so nobody can forge one. The tools
        # switch back to the rights of user_id.
        analysis = self.sudo().create({
            "question": question, "dataset": dataset, "user_id": self.env.uid,
            "provider": provider, "model": model,
            "previous_id": previous.id, "voice": bool(spoken)})
        result = agent.run(analysis)
        results = [step["result"] for step in result["trace"]]
        analysis.write({
            "state": "failed" if result["error"] else "done",
            "answer": result["answer"],
            "error": result["error"],
            "tool_trace": result["trace"],
            "evidence": result["evidence"],
            "unverified_numbers": ", ".join(number_check.unverified(
                # The LLM is told the date: the current year is not an invented number
                result["answer"] or "", f"{question} {previous.question or ''} {fields.Date.today().year}",
                results + [step["result"] for step in previous.tool_trace or []])),
            "duration": time.monotonic() - started,
            **self._freshness_vals(results),
        })
        return analysis.sudo(False)

    @api.model
    def _freshness_vals(self, results):
        """Origin of the numbers: the last tool that read metrics or alerts says it."""
        for result in reversed(results):
            if "computed_at" in result:
                computed_at = result["computed_at"]
                return {
                    "source": result["source"],
                    "stale": any(r.get("stale") for r in results),
                    "computed_at": computed_at and datetime.fromisoformat(
                        computed_at).replace(tzinfo=None),
                }
        return {}

    def get_card(self):
        """What the AI Analyst screen shows, read with the user's own rights."""
        self.ensure_one()
        card, = self.read(["question", "dataset", "state", "answer", "error", "tool_trace",
                           "unverified_numbers", "source", "stale", "computed_at", "provider",
                           "model", "duration"])
        evidence = sorted(self.evidence or [], key=lambda item: item["model"])
        card["evidence"] = [{
            "model": model,
            "label": self.env[model]._description,
            "ids": [item["id"] for item in items],
        } for model, items in groupby(evidence, key=lambda item: item["model"])]
        card["proposal"] = self.proposal_ids.read(["kind", "reason", "state"])[:1]
        return card

    @api.model
    def get_provider(self):
        """Which LLM answers, for the badge of the screen, and whether one can talk to it."""
        self.browse().check_access("read")
        provider, model = llm.config()
        return {"provider": provider, "model": model, "voice": voice.model()}

    @api.model
    def start_voice(self, offer):
        """Open a voice session for the browser. The API key stays here."""
        self.browse().check_access("read")
        if not isinstance(offer, str) or not 0 < len(offer) <= voice.MAX_OFFER:
            raise UserError(self.env._("The browser sent an unreadable audio offer."))
        try:
            return voice.open_session(offer)
        except llm.ProviderError as exc:
            raise UserError(self.env._("The voice could not start: %s.", exc)) from None
