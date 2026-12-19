import { Component, onWillStart, proxy, t, useProps } from "@odoo/owl";
import { _t } from "@web/core/l10n/translation";
import { deserializeDateTime, formatDateTime } from "@web/core/l10n/dates";
import { registry } from "@web/core/registry";
import { useChart } from "@web/core/utils/chart_hook";
import { useService } from "@web/core/utils/hooks";
import { standardActionServiceProps } from "@web/webclient/actions/action_plugin";
import { rememberDataset, rememberedDataset } from "../dataset";

const KPIS = [
    ["page_view", _t("Page views")],
    ["product_view", _t("Product views")],
    ["search", _t("Searches")],
    ["add_to_cart", _t("Add to cart")],
    ["checkout_started", _t("Checkouts started")],
    ["checkout_error", _t("Checkout errors")],
    ["order_confirmed", _t("Orders")],
];

const percent = (value) => `${(value * 100).toFixed(1)}%`;

/** One line over time. A point without data is a gap, not a zero. */
class OverviewChart extends Component {
    static template = "vela_ai_agent.OverviewChart";
    props = useProps({
        label: t.string(),
        color: t.string(),
        labels: t.array(),
        values: t.array(),
        isRatio: t.boolean().optional(),
    });

    chart = useChart(() => ({
        type: "line",
        data: {
            labels: this.props.labels,
            datasets: [
                {
                    label: this.props.label,
                    data: this.props.values,
                    borderColor: this.props.color,
                    backgroundColor: this.props.color,
                    borderWidth: 2,
                    pointRadius: 2,
                },
            ],
        },
        options: {
            maintainAspectRatio: false,
            animation: false,
            interaction: { mode: "index", intersect: false },
            plugins: {
                legend: { display: false },
                tooltip: {
                    callbacks: {
                        label: ({ parsed }) => (this.props.isRatio ? percent(parsed.y) : `${parsed.y}`),
                    },
                },
            },
            scales: {
                x: { grid: { display: false }, ticks: { maxRotation: 0, autoSkipPadding: 16 } },
                y: {
                    beginAtZero: true,
                    ticks: {
                        maxTicksLimit: 5,
                        callback: (value) => (this.props.isRatio ? percent(value) : value),
                    },
                },
            },
        },
    }));
}

export class Overview extends Component {
    static template = "vela_ai_agent.Overview";
    static components = { OverviewChart };
    props = useProps(standardActionServiceProps);

    setup() {
        this.orm = useService("orm");
        this.action = useService("action");
        this.kpis = KPIS;
        this.state = proxy({ dataset: rememberedDataset(), hours: 24, segment: "all", data: null, loading: false });
        onWillStart(() => this.load());
    }

    async load() {
        this.state.loading = true;
        try {
            this.state.data = await this.orm.call("vela.analytics.metric", "get_overview", [
                this.state.dataset,
                this.state.hours,
                this.state.segment,
            ]);
        } finally {
            this.state.loading = false;
        }
    }

    onFilter(name, ev) {
        const value = ev.target.value;
        this.state[name] = name === "hours" ? Number(value) : value;
        if (name === "dataset") {
            rememberDataset(value);
        }
        return this.load();
    }

    get labels() {
        return this.state.data.points.map(({ start }) => deserializeDateTime(start).toFormat("HH:mm"));
    }

    values(key) {
        return this.state.data.points.map((point) => point[key]);
    }

    percent(value) {
        return value === null ? "–" : percent(value);
    }

    measure(alert, value) {
        return alert.is_ratio ? percent(value) : value.toFixed(1);
    }

    date(value) {
        return formatDateTime(deserializeDateTime(value));
    }

    openAlert(id) {
        this.action.doAction({
            type: "ir.actions.act_window",
            res_model: "vela.analytics.alert",
            res_id: id,
            views: [[false, "form"]],
        });
    }
}

registry.category("actions").add("vela_ai_agent.overview", Overview);
