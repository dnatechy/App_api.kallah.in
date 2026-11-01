"""Consistent JSON response envelope for all modules."""
from flask import g, jsonify


def success(data: dict | list, status: int = 200):
    return jsonify({
        "success": True,
        "data": data,
        "request_id": g.get("request_id"),
    }), status


def failure(code: str, message: str, status: int, *, details: dict | None = None):
    return jsonify({
        "success": False,
        "error": {"code": code, "message": message, **({"details": details} if details is not None else {})},
        "request_id": g.get("request_id"),
    }), status
