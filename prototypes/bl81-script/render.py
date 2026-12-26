import json,sys,asyncio,subprocess,glob
from playwright.sync_api import sync_playwright
W='/opt/MoonieXHQ/Work/bl-ep81'
mode=sys.argv[1]; TL=json.load(open(sys.argv[2]))
C=sorted(glob.glob('/root/.cache/ms-playwright/chromium-*/chrome-linux*/chrome'))[-1]
with sync_playwright() as pw:
    b=pw.chromium.launch(executable_path=C,args=['--no-sandbox','--allow-file-access-from-files'])
    pg=b.new_page(viewport={'width':1080,'height':1920})
    pg.goto('file://'+W+'/scene.html'); pg.evaluate("document.fonts.load('800 40px K','ก1')"); pg.evaluate("document.fonts.load('600 40px K','ก1')")
    if mode=='still':
        for t in map(float,sys.argv[3].split(',')):
            pg.evaluate('([t,T])=>render(t,T)',[t,TL]); pg.evaluate('document.fonts.ready'); pg.wait_for_timeout(300)
            pg.screenshot(path=f'{W}/out/still_{t:g}.png')
    else:
        dur=TL['lines'][-1]['end']
        ff=subprocess.Popen(['nice','-n','10','ffmpeg','-y','-loglevel','error','-f','image2pipe','-framerate','30','-i','-','-c:v','libx264','-preset','veryfast','-crf','19','-pix_fmt','yuv420p',sys.argv[3]],stdin=subprocess.PIPE)
        for i in range(int(dur*30)):
            pg.evaluate('([t,T])=>render(t,T)',[i/30,TL])
            ff.stdin.write(pg.screenshot(type='jpeg',quality=92))
        ff.stdin.close(); ff.wait()
    b.close()
