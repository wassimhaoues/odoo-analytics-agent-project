import { Component, onWillStart, onWillUnmount, proxy, useProps } from "@odoo/owl";
import { _t } from "@web/core/l10n/translation";
import { deserializeDateTime, formatDateTime } from "@web/core/l10n/dates";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { standardActionServiceProps } from "@web/webclient/actions/action_plugin";
import { VoiceCall } from "./voice_call";

const KINDS = { follow_up: _t("Follow-up activity"), replenishment: _t("Draft replenishment request") };
const SOURCES = { local: _t("Odoo (local)"), pipeline: _t("Spark pipeline") };

/** Asks a question, shows the answer with its proof. The server does all the work (ask). */
export class AiAnalyst extends Component {
    static template = "vela_ai_agent.Analyst";
    props = useProps(standardActionServiceProps);

    setup() {
        this.orm = useService("orm");
        this.action = useService("action");
        // "Ask the analyst" on an alert fills in the question; the user still presses Ask
        const { question = "", dataset = "real" } = this.props.action.params || {};
        this.state = proxy({ question, dataset, busy: false, error: "", cards: [], provider: {},
            // The call: "" (none), "connecting", "listening" or "reading"
            call: "", heard: "", said: "" });
        onWillStart(async () => {
            this.state.provider = await this.orm.call("vela.ai.analysis", "get_provider", []);
        });
        onWillUnmount(() => this.call?.close());
    }

    async ask() {
        const question = this.state.question.trim();
        if (!question || this.state.busy) {
            return;
        }
        this.state.busy = true;
        this.state.error = "";
        try {
            await this.answer(question);
            this.state.question = "";
        } catch (error) {
            this.state.error = error.data?.message || _t("The question could not be sent.");
        } finally {
            this.state.busy = false;
        }
    }

    /** The same path for a written and a spoken question: the server answers, the card shows it. */
    async answer(question, options = {}) {
        const ids = await this.orm.call("vela.ai.analysis", "ask", [question, this.state.dataset], options);
        const card = await this.orm.call("vela.ai.analysis", "get_card", [ids]);
        this.state.cards.unshift(card);
        return card;
    }

    async startCall() {
        this.state.error = "";
        this.state.heard = this.state.said = "";
        this.previous = undefined;
        this.call = new VoiceCall({
            connect: (offer) => this.orm.call("vela.ai.analysis", "start_voice", [offer]),
            answer: (question) => this.answerAloud(question),
            onState: (state) => (this.state.call = state),
            onHeard: (text) => (this.state.heard = text),
            onSaid: (text) => (this.state.said = text),
            onError: (message) => (this.state.error = message),
        });
        await this.call.start();
    }

    async answerAloud(question) {
        const card = await this.answer(question, { previous_id: this.previous, spoken: true });
        if (card.state !== "done") {
            return _t("The question was not answered: %s", card.error);
        }
        this.previous = card.id;
        return card.unverified_numbers
            ? _t("%s Tell the user to check the numbers on the screen.", card.answer)
            : card.answer;
    }

    async onKeydown(ev) {
        if (ev.key === "Enter" && (ev.ctrlKey || ev.metaKey)) {
            await this.ask();
        }
    }

    kind(proposal) {
        return KINDS[proposal.kind];
    }

    source(card) {
        return SOURCES[card.source];
    }

    date(value) {
        return formatDateTime(deserializeDateTime(value));
    }

    json(value) {
        return JSON.stringify(value, null, 2);
    }

    open(model, ids, name) {
        this.action.doAction({
            type: "ir.actions.act_window",
            name,
            res_model: model,
            ...(ids.length === 1
                ? { res_id: ids[0], views: [[false, "form"]] }
                : { domain: [["id", "in", ids]], views: [[false, "list"], [false, "form"]] }),
        });
    }
}

registry.category("actions").add("vela_ai_agent.analyst", AiAnalyst);
