from dash import html

THEME = {
    "bg": "#f4f6f8",
    "surface": "#ffffff",
    "sidebar": "#182230",
    "border": "#e2e8f0",
    "text_primary": "#0f172a",
    "text_muted": "#64748b",
    "swiss_red": "#c8102e",
    "teal": "#0f766e",
    "aviation_blue": "#0369a1",
}
CARD_STYLE = {
    "backgroundColor": THEME["surface"],
    "border": f"1px solid {THEME['border']}",
    "borderRadius": "12px",
    "padding": "16px 20px",
    "boxShadow": "0 1px 3px rgba(15, 23, 42, 0.04)",
}


def build_kpi_card(title: str, value: str, subtitle: str, accent: str = "#0f172a"):
    return html.Div(
        style={
            **CARD_STYLE,
            "flex": "1",
            "minWidth": "195px",
            "borderTop": f"3px solid {accent}",
            "padding": "12px 16px",
        },
        children=[
            html.Div(
                title,
                style={
                    "fontSize": "11px",
                    "fontWeight": "700",
                    "textTransform": "uppercase",
                    "color": THEME["text_muted"],
                },
            ),
            html.Div(
                value,
                style={
                    "fontSize": "24px",
                    "fontWeight": "700",
                    "fontVariantNumeric": "tabular-nums",
                    "color": accent,
                    "margin": "4px 0",
                },
            ),
            html.Div(subtitle, style={"fontSize": "11px", "color": THEME["text_muted"]}),
        ],
    )


def nav_button(label: str, icon: str, button_id: str, active: bool):
    return html.Button(
        [html.Span(icon, style={"marginRight": "10px", "fontSize": "15px"}), html.Span(label)],
        id=button_id,
        n_clicks=0,
        style={
            "width": "100%",
            "textAlign": "left",
            "padding": "11px 14px",
            "marginBottom": "6px",
            "borderRadius": "8px",
            "border": "none",
            "backgroundColor": THEME["swiss_red"] if active else "transparent",
            "color": "#ffffff" if active else "#cbd5e1",
            "fontWeight": "600" if active else "500",
            "fontSize": "13px",
            "cursor": "pointer",
            "display": "flex",
            "alignItems": "center",
        },
    )
