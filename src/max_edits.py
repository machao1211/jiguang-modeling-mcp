# SPDX-License-Identifier: Apache-2.0
"""Desktop post-write checks. A readback can issue a save-continuation, never write permission."""
from time import monotonic
from uuid import uuid4

from scene_guard import Blocked
from max_verify import VerificationPending, verify_edit


class EditReview:
    def __init__(self, guard):
        self.guard = guard
        self.pending = None

    async def finish(self, before, tool, args, response, *, recovery=False):
        try:
            after = await verify_edit(self.guard.client, before, tool, args, response)
        except Exception as exc:
            reason = str(exc) if isinstance(exc, Blocked) else f'读回异常（{type(exc).__name__}）'
            if isinstance(exc, VerificationPending) and not recovery:
                key = uuid4().hex
                self.pending = (key, monotonic() + 120, before, tool, args, response['result'])
                response['reviewKey'] = key
                action = '请调用 review_last_edit 只读复核一次，不要重发写入。'
            else:
                action = '先只读核对实际结果，重新预检后只补缺项。其余安全步骤继续，避免重复写入。'
            response['warnings'] = [*(response.get('warnings') or []), f'写入已返回，复核未通过。{reason} {action}']
            return
        key = uuid4().hex
        self.guard.continuation = (key, after)
        response['continueEdit'] = key
        response['verifiedRevision'] = after.revision

    async def review_last_edit(self, review_key: str) -> dict[str, object]:
        """只读复核上次写入。仅传同一任务刚返回的 reviewKey，单次有效，不重发操作。"""
        if self.guard.lock.locked():
            return dict(ok=False, message='操作正在进行，请勿重复提交。')
        async with self.guard.lock:
            pending = self.pending
            if not pending or pending[0] != review_key or monotonic() > pending[1]:
                return dict(ok=False, message='复核标识无效或已过期，请只读核对现场。')
            self.pending = None
            _, _, before, tool, args, result = pending
            response = dict(result=result)
            await self.finish(before, tool, args, response, recovery=True)
            response['ok'] = 'continueEdit' in response
            return response
