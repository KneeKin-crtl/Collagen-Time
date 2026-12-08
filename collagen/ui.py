"""Streamlit presentation helpers for the fiber analysis workstation."""
import base64
from functools import lru_cache

import numpy as np
import pandas as pd
import streamlit as st

from .resources import asset_path

SETUP = 'Image Setup'
DETECTION = 'Fiber Detection'
REVIEW = 'Review & Correction'
RESULTS = 'Results & Export'
STAGE_KEY = 'workflow-stage'


def open_stage(stage):
    st.session_state[STAGE_KEY] = stage


@lru_cache(maxsize=1)
def style_sheet():
    return (asset_path('fiber_editor/lab-theme.css').read_text(encoding='utf-8')+'\n'
            +asset_path('lab-ui.css').read_text(encoding='utf-8'))


@lru_cache(maxsize=1)
def logo_url():
    return 'data:image/png;base64,'+base64.b64encode(asset_path('collagen.png').read_bytes()).decode('ascii')


def laboratory_header():
    st.html('<style>'+style_sheet()+'</style>')
    with st.container(key='lab-header'):
        brand, actions = st.columns([3, 2], vertical_alignment='center')
        with brand:
            st.html(f'<header class="lab-header"><img class="lab-logo" src="{logo_url()}" '
                    'alt="Collagen Fiber Analyzer custom logo" width="34" height="34">'
                    '<div><h1>Collagen Fiber Analyzer</h1><p>Microscopy review and measurement</p></div></header>')
        with actions:
            with st.container(key='header-actions', horizontal=True, horizontal_alignment='right'):
                st.button('Open image', on_click=open_stage, args=(SETUP,), key='open-image')
                st.button('Export results', on_click=open_stage, args=(RESULTS,), key='open-results',
                          type='primary')


def empty_workspace():
    st.info('Use the original microscope image and enter its verified calibration under Analysis settings.')


def quantitative_summary(measurable):
    """Display statistics for the same eligible rows used by the measurement export."""
    st.metric('Measurable fibers', len(measurable))
    if measurable.empty:
        st.info('No fibers currently meet the measurement criteria.')
        return
    columns = st.columns(2)
    for column, field, label in zip(columns, ('length_um', 'mean_diameter_um'),
                                    ('Length (µm)', 'Approximate diameter (µm)')):
        values = measurable[field].dropna()
        with column:
            st.markdown(f'**{label}**')
            if values.empty:
                st.caption('No measured values.')
                continue
            metrics = st.columns(3)
            for cell, title, value in zip(metrics, ('Mean', 'Median', 'Sample SD'),
                                          (values.mean(), values.median(), values.std())):
                cell.metric(title, f'{value:.4g}' if pd.notna(value) else '—')
            if values.min() == values.max():
                counts, labels = [len(values)], [f'{values.iloc[0]:.5g}']
            else:
                counts, edges = np.histogram(values, bins=min(16, max(1, int(np.sqrt(len(values))))))
                labels = [f'{index + 1}. {left:.5g}–{right:.5g}'
                          for index, (left, right) in enumerate(zip(edges[:-1], edges[1:]))]
            st.bar_chart(pd.DataFrame({'Range (µm)': labels, 'Fibers': counts}), x='Range (µm)',
                         y='Fibers', sort=False, color='#3D7566', height=205)


def measurement_table(table):
    """Order and label existing columns without changing table/export data."""
    first=['fiber_id','length_um','mean_diameter_um','diameter_sd_um','area_um2',
           'effective_classification','manual_reviewed','included_in_measurement_statistics','exclusion_reason']
    order=[name for name in first if name in table]+[name for name in table if name not in first]
    st.dataframe(table,hide_index=True,column_order=order,column_config={
        'fiber_id':st.column_config.NumberColumn('Fiber ID'),
        'length_um':st.column_config.NumberColumn('Length (µm)'),
        'mean_diameter_um':st.column_config.NumberColumn('Mean diameter (µm, approx.)'),
        'diameter_sd_um':st.column_config.NumberColumn('Diameter SD (µm)'),
        'area_um2':st.column_config.NumberColumn('Area (µm²)'),
        'review_approved':st.column_config.CheckboxColumn('Review approved (green)'),
        'included_in_measurement_statistics':st.column_config.CheckboxColumn('Included in measurements'),
    })
