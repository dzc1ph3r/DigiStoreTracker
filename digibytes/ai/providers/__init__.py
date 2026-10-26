"""Explicitly configured model adapters; importing them creates no connections."""

from .chat import CloudProvider, OllamaProvider

__all__ = ['CloudProvider', 'OllamaProvider']
