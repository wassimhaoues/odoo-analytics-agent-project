import { Component, onWillStart, proxy, useProps } from "@odoo/owl";
import { _t } from "@web/core/l10n/translation";
import { deserializeDateTime, formatDateTime } from "@web/core/l10n/dates";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { standardActionServiceProps } from "@web/webclient/actions/action_plugin";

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
        this.state = proxy({ question, dataset, busy: false, error: "", cards: [], provider: {} });
        onWillStart(async () => {
            this.state.provider = await this.orm.call("vela.ai.analysis", "get_provider", []);
        });
    }

    async ask() {
        const question = this.state.question.trim();
        if (!question || this.state.busy) {
            return;
        }
        this.state.busy = true;
        this.state.error = "";
        try {
            const ids = await this.orm.call("vela.ai.analysis", "ask", [
                question,
                this.state.dataset,
            ]);
            const card = await this.orm.call("vela.ai.analysis", "get_card", [ids]);
            this.state.cards.unshift(card);
            this.state.question = "";
        } catch (error) {
            this.state.error = error.data?.message || _t("The question could not be sent.");
        } finally {
            this.state.busy = false;
        }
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
