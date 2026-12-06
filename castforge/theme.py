"""Shared colours / fonts / ttk styling."""
from tkinter import ttk

BG, PANEL, PANEL2, PANEL3 = "#16171d", "#1f2029", "#2a2c38", "#3a3d4f"
FG, MUTED, ACCENT = "#e8e8ee", "#9496a6", "#4f7cff"
RED, GREEN, AMBER = "#e5484d", "#30a46c", "#f5a524"
FONT = ("Segoe UI", 10)
FONT_B = ("Segoe UI Semibold", 10)
FONT_SMALL = ("Segoe UI", 9)
STATE_COLORS = {"live": GREEN, "connecting": AMBER, "reconnecting": AMBER, "error": RED, "off": MUTED}


def apply(root):
    st = ttk.Style(root)
    st.theme_use("clam")
    st.configure(".", background=PANEL, foreground=FG, fieldbackground=PANEL2, font=FONT,
                 bordercolor=PANEL2, lightcolor=PANEL2, darkcolor=PANEL2, troughcolor=BG,
                 selectbackground=ACCENT, selectforeground="white", insertcolor=FG)
    st.configure("TFrame", background=BG)
    st.configure("Panel.TFrame", background=PANEL)
    st.configure("TLabelframe", background=PANEL, bordercolor=PANEL2, relief="solid")
    st.configure("TLabelframe.Label", background=PANEL, foreground=MUTED, font=FONT_B)
    st.configure("TLabel", background=PANEL)
    st.configure("Muted.TLabel", foreground=MUTED, font=FONT_SMALL)
    st.configure("Status.TLabel", background=BG, foreground=MUTED)
    st.configure("TCheckbutton", background=PANEL)
    st.map("TCheckbutton", background=[("active", PANEL)])
    st.configure("TRadiobutton", background=PANEL)
    st.configure("TButton", background=PANEL2, padding=(8, 3))
    st.map("TButton", background=[("active", PANEL3), ("pressed", ACCENT)])
    st.configure("Accent.TButton", background=ACCENT, foreground="white")
    st.configure("TCombobox", arrowcolor=FG, background=PANEL2)
    st.map("TCombobox", fieldbackground=[("readonly", PANEL2)], foreground=[("readonly", FG)],
           selectbackground=[("readonly", PANEL2)])
    root.option_add("*TCombobox*Listbox.background", PANEL2)
    root.option_add("*TCombobox*Listbox.foreground", FG)
    root.option_add("*TCombobox*Listbox.selectBackground", ACCENT)
    st.configure("TNotebook", background=PANEL, borderwidth=0)
    st.configure("TNotebook.Tab", background=PANEL2, padding=(10, 4))
    st.map("TNotebook.Tab", background=[("selected", ACCENT)], foreground=[("selected", "white")])
    st.configure("Treeview", background=PANEL2, fieldbackground=PANEL2, rowheight=24)
    st.configure("Treeview.Heading", background=PANEL, foreground=MUTED)
    st.configure("TSpinbox", arrowcolor=FG, background=PANEL2)
    st.configure("Horizontal.TScale", background=PANEL)
    st.configure("Horizontal.TProgressbar", background=ACCENT)
    st.configure("TEntry", fieldbackground=PANEL2)
