"""Keep the tag list cache coherent across request-scoped commits."""

from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncSession

from app.services.cache_service import CACHE_TAG_LIST, cache


class TagCacheCoordinator:
    generation = 0

    def changed(self, db: AsyncSession) -> None:
        # Evict immediately so readers do not use a value from before this
        # write. Evict again after commit because a reader can refill the old
        # value while the transaction is still uncommitted.
        self.generation += 1
        cache.delete(CACHE_TAG_LIST)
        db.info['_tag_cache_pending'] = True
        if db.info.get('_tag_cache_listener'):
            return
        db.info['_tag_cache_listener'] = True

        def committed(session) -> None:
            if session.in_nested_transaction():
                return
            if session.info.pop('_tag_cache_pending', False):
                self.generation += 1
                cache.delete(CACHE_TAG_LIST)

        def rolled_back(session, _previous_transaction) -> None:
            # A root rollback cancels the pending change. A nested rollback
            # may still leave tag changes in the outer transaction.
            if not session.in_transaction():
                session.info.pop('_tag_cache_pending', None)

        event.listen(db.sync_session, 'after_commit', committed)
        event.listen(db.sync_session, 'after_soft_rollback', rolled_back)


tag_cache = TagCacheCoordinator()
