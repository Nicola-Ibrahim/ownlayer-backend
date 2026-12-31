"""HTTP dependencies for browser sessions and authenticated request identity."""

from typing import Annotated

from fastapi import Depends

from api.core.security.request_identity import (
    RequestIdentity,
    browser_request_identity,
    request_identity,
)
from api.identity.authentication.credentials import BrowserCredentials

BrowserIdentity = Annotated[BrowserCredentials, Depends(browser_request_identity)]
Credentials = Annotated[RequestIdentity, Depends(request_identity)]
