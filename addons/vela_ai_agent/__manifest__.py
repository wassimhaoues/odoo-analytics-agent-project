{
    "name": "Vela AI Agent",
    "summary": "AI analyst for the Vela Tech store: explains alerts with measured evidence "
               "and proposes actions that a manager approves.",
    "description": """
docs/plans/0003-vela-ai-agent.md, ADR 0012 and 0013.

- The code calculates, the LLM explains: every number comes from a tool.
- The agent proposes, a person decides: it never confirms a purchase.
""",
    "version": "20.0.1.1.0",
    "category": "Website/Website",
    "author": "Vela Tech study project",
    "license": "LGPL-3",
    "depends": ["vela_analytics", "purchase", "mail"],
    "external_dependencies": {"python": ["openai"]},    # docker/odoo/Dockerfile
    "data": [
        "security/ai_security.xml",
        "security/ir.access.csv",
        "views/ai_analysis_views.xml",
        "views/ai_proposal_views.xml",
        "views/analytics_views.xml",
        "views/res_config_settings_views.xml",
        "views/menus.xml",
    ],
    "assets": {
        "web.assets_backend": [
            "vela_ai_agent/static/src/dataset.js",
            "vela_ai_agent/static/src/analyst/voice_call.js",
            "vela_ai_agent/static/src/analyst/orb.js",
            "vela_ai_agent/static/src/analyst/analyst.scss",
            "vela_ai_agent/static/src/analyst/analyst.js",
            "vela_ai_agent/static/src/analyst/analyst.xml",
            "vela_ai_agent/static/src/overview/overview.js",
            "vela_ai_agent/static/src/overview/overview.xml",
        ],
    },
    "installable": True,
    "application": True,
}
