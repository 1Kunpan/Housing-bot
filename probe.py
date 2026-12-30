import asyncio, json, os, re
from pathlib import Path
from playwright.async_api import async_playwright
import monitor as m, stabilized as rs
async def main():
    cfg=json.load(open("config.json")); js=Path("extract.js").read_text(); w="|".join(m.ALIASES.get(a.lower(),a) for a in cfg["wanted_areas"])
    known=set()
    async with async_playwright() as p:
        b=await p.chromium.launch()
        for s in json.load(open("sites.json")):
            if s.get("kind")!="stabilized": continue
            c=await b.new_context(locale="en-US",timezone_id="America/New_York")
            try:
                pg=await asyncio.wait_for(m.read_site(c,s,js),150); L=rs.listings(pg,s); F={rs.unit_key(x):x for x in L if rs.fits(x,cfg,m.OTHER_AREA,w)}
                print("####",s["name"],"всего",len(L),"подходит",len(F),"не видели",len(set(F)-known))
                for k,x in list(F.items())[:60]: print("  ",'=' if k in known else '+',k,"|",x["address"],"|",x["price"],x["beds"],"|",rs.note(x,s),"|",rs.link_for(x,s)[:90])
                if not F: print("  sample",[x["text"] for x in L[:3]])
                known|=set(F)
            except Exception as e: print("####",s["name"],type(e).__name__,e)
asyncio.run(main())
