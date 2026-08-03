"""Control-plane HTTP service for the connector framework."""

from control_plane_api.app import create_app

__all__ = ["create_app"]
__version__ = "0.1.0"
