from pathlib import Path

import streamlit as st
from ui import brand, guard

from tenderpilot.bootstrap import Workspace
from tenderpilot.demo import seed

st.set_page_config(
    page_title="TenderPilot AI",
    page_icon=":material/flight_takeoff:",
    layout="wide",
    initial_sidebar_state="auto",
)
st.html(Path(__file__).with_name("theme.css"))
pages = [
    st.Page("pages/Dashboard.py", title="Dashboard", icon=":material/dashboard:", default=True),
    st.Page("pages/Profile.py", title="Business Profile", icon=":material/domain:"),
    st.Page("pages/1_Documents.py", title="Documents", icon=":material/folder_open:"),
    st.Page("pages/Opportunities.py", title="Opportunities", icon=":material/travel_explore:"),
    st.Page("pages/2_Applications.py", title="Applications", icon=":material/assignment:"),
    st.Page("pages/Activity.py", title="Agent Activity", icon=":material/monitoring:"),
    st.Page("pages/3_Notifications.py", title="Notifications", icon=":material/notifications:"),
]
current = st.navigation(pages, position="hidden")
with st.sidebar:
    brand()
    st.caption("WORKSPACE")
    for page in pages:
        if page.title == "Agent Activity":
            st.divider()
            st.caption("MONITORING")
        with st.container(key="active-nav" if current.title == page.title else None):
            st.page_link(page, width="stretch")
    st.divider()
    st.badge("Simulated submissions", color="green", icon=":material/shield:")
    st.caption("South Africa  ·  SAST")
with guard():
    workspace = Workspace()
    if workspace.tenderpilot_demo:
        st.sidebar.badge("Fictional demo", icon=":material/science:", color="blue")
        seed(workspace.business_id)
    if "notice" in st.session_state:
        st.success(st.session_state.pop("notice"))
    current.run()
