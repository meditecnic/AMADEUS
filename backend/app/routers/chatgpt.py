"""Signing in with ChatGPT. The browser and the tokens stay on the backend's side; the page only sees how it stands."""

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from app.services.chatgpt_account import AlreadySignedIn, chatgpt_account
from app.services.model_catalog import model_catalog
from app.services.model_discovery import choose_plan_model
from app.services.provider_runtime import provider_model_cache

router = APIRouter(prefix="/api/providers/chatgpt", tags=["providers"])


class SignIn(BaseModel):
    another: bool = False


def _forget_models() -> None:
    provider_model_cache.clear("chatgpt")
    model_catalog.clear_discovery("chatgpt")


async def _connected() -> None:
    _forget_models()
    await choose_plan_model(refresh=True)


@router.get("/account")
async def account_status():
    return await chatgpt_account.status()


@router.post("/sign-in")
async def sign_in(body: SignIn):
    try:
        await chatgpt_account.sign_in(another=body.another, then=_connected)
    except AlreadySignedIn:
        raise HTTPException(409, detail={"code": "already_signed_in"}) from None
    return await chatgpt_account.status()


@router.delete("/sign-in")
async def cancel_sign_in():
    await chatgpt_account.cancel_sign_in()
    return await chatgpt_account.status()


@router.delete("/account")
async def sign_out():
    await chatgpt_account.sign_out()
    _forget_models()
    return await chatgpt_account.status()
