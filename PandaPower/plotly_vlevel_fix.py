"""Voltage-level plotting workaround for pandapower.

Exclude both two-winding and three-winding transformers from
the graph used to identify voltage-level groups.

The installed pandapower function is left unchanged.
"""

import inspect
import types
from functools import wraps

from pandapower.plotting.plotly import vlevel_plotly as _original_vlevel_plotly

import math
from copy import deepcopy

from pandapower.toolbox import select_subnet


__all__ = ["vlevel_plotly_fixed"]


def _build_fixed_plotter():
    """Create a copy of vlevel_plotly with corrected graph construction."""
    original_create_nxgraph = _original_vlevel_plotly.__globals__.get(
        "create_nxgraph"
    )

    if original_create_nxgraph is None:
        raise RuntimeError(
            "This workaround is incompatible with the installed pandapower "
            "implementation: vlevel_plotly does not reference create_nxgraph "
            "in its global namespace."
        )

    graph_signature = inspect.signature(original_create_nxgraph)

    required_parameters = {"include_trafos", "include_trafo3ws"}
    if not required_parameters.issubset(graph_signature.parameters):
        raise RuntimeError(
            "This workaround requires create_nxgraph to support "
            "'include_trafos' and 'include_trafo3ws'."
        )

    @wraps(original_create_nxgraph)
    def plotting_create_nxgraph(*args, **kwargs):
        bound = graph_signature.bind_partial(*args, **kwargs)
        bound.arguments["include_trafos"] = False
        bound.arguments["include_trafo3ws"] = False

        return original_create_nxgraph(*bound.args, **bound.kwargs)

    plot_globals = dict(_original_vlevel_plotly.__globals__)
    plot_globals["create_nxgraph"] = plotting_create_nxgraph

    fixed_plotter = types.FunctionType(
        _original_vlevel_plotly.__code__,
        plot_globals,
        name="vlevel_plotly_fixed",
        argdefs=_original_vlevel_plotly.__defaults__,
        closure=_original_vlevel_plotly.__closure__,
    )

    fixed_plotter.__kwdefaults__ = (
        _original_vlevel_plotly.__kwdefaults__
    )

    return fixed_plotter


_fixed_plotter = _build_fixed_plotter()


@wraps(_original_vlevel_plotly)
def vlevel_plotly_fixed(net, *args, min_vn_kv=None, **kwargs):
    """Plot the network with corrected voltage-level grouping.

    Parameters
    ----------
    net : pandapowerNet
        Source network.

    min_vn_kv : float or None, keyword-only
        Minimum nominal bus voltage in kV, inclusive.
        None plots all voltage levels.

        A branch is retained only when all its terminal buses
        are retained in the plotting subnet.

    *args, **kwargs
        Other arguments forwarded to pandapower's vlevel_plotly.

    Returns
    -------
    plotly.graph_objects.Figure
        Generated figure.

    Notes
    -----
    The original network is not modified.
    The filtered network is for visualization, not an electrical
    equivalent of the original network.
    """
    if min_vn_kv is None:
        plot_net = deepcopy(net)

    else:
        try:
            threshold = float(min_vn_kv)
        except (TypeError, ValueError):
            raise ValueError(
                "min_vn_kv must be a finite, non-negative number or None."
            ) from None

        if not math.isfinite(threshold) or threshold < 0:
            raise ValueError(
                "min_vn_kv must be a finite, non-negative number or None."
            )

        selected_buses = net.bus.index[
            net.bus["vn_kv"] >= threshold
        ]

        if selected_buses.empty:
            raise ValueError(
                f"No buses have vn_kv >= {threshold:g} kV."
            )

        plot_net = select_subnet(
            net,
            buses=selected_buses.tolist(),
            include_switch_buses=False,
            include_results=False,
            keep_everything_else=False,
        )

    return _fixed_plotter(plot_net, *args, **kwargs)