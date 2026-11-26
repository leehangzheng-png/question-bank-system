"""Release file occupancy after the outer ASGI transfer, including disconnects."""
from starlette.types import ASGIApp, Receive, Scope, Send

LEASE_SCOPE_KEY = 'export_task_read_leases'


class ExportReadLeaseMiddleware:
    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send):
        if scope['type'] != 'http':
            await self.app(scope, receive, send)
            return
        leases = []
        scope[LEASE_SCOPE_KEY] = leases
        try:
            await self.app(scope, receive, send)
        finally:
            for lease in leases:
                lease.release()
