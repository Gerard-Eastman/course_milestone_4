import asyncio
async def main():
    s=await asyncio.start_server(lambda r,w:(w.close()),'127.0.0.1',6379)
    async with s: await s.serve_forever()
asyncio.run(main())
