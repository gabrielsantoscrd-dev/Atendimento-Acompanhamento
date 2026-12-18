import uvicorn

if __name__ == "__main__":
    # O caminho correto é pasta src -> pasta api -> arquivo main
    uvicorn.run("src.api.main:app", host="0.0.0.0", port=8000, reload=True)