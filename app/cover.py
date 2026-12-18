"""Choose the final video frame and center its artwork without resizing the cover."""

import logging
from pathlib import Path
import subprocess

import numpy as np
from PIL import Image, ImageFilter, ImageOps


logger = logging.getLogger(__name__)


def _frames(video, fps=4, w=96, h=170):
    raw = subprocess.run(
        ['ffmpeg', '-v', 'error', '-i', video, '-vf', f'fps={fps},scale={w}:{h},format=gray',
         '-f', 'rawvideo', '-'], capture_output=True, check=True).stdout
    return np.frombuffer(raw, np.uint8).reshape(-1, h, w).astype(float)


def last_scene_start(video, fps=4):
    frames = _frames(video, fps)
    if not len(frames):
        raise ValueError('У відео немає кадрів')
    similarity = np.abs(frames - frames[-1]).mean((1, 2))
    index = len(frames) - 1
    while index > 0 and similarity[index-1] < 25:
        index -= 1
    return index / fps, len(frames) / fps


def artwork_box(frame, reference):
    import cv2

    # Detect only the catalogue painting. Frame objects that cannot be matched are never used.
    ref = ImageOps.grayscale(reference)
    ref.thumbnail((640, 640), Image.Resampling.LANCZOS)
    view = ImageOps.grayscale(frame)
    view.thumbnail((920, 920), Image.Resampling.LANCZOS)
    contrast = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8))
    gray_ref = contrast.apply(np.asarray(ref))
    gray_frame = contrast.apply(np.asarray(view))
    detector = cv2.SIFT_create(nfeatures=2600, contrastThreshold=.018)
    a, des_a = detector.detectAndCompute(gray_ref, None)
    b, des_b = detector.detectAndCompute(gray_frame, None)
    if des_a is None or des_b is None or min(len(a), len(b)) < 10:
        return None, 'Недостатньо деталей полотна для пошуку за фото з каталогу.'
    matcher = cv2.BFMatcher()
    seen = set()
    matches = []
    for pair in sorted(matcher.knnMatch(des_a, des_b, k=2), key=lambda p: p[0].distance if p else 1e9):
        if len(pair) == 2 and pair[0].distance < .76 * pair[1].distance and pair[0].trainIdx not in seen:
            matches.append(pair[0])
            seen.add(pair[0].trainIdx)
    if len(matches) < 9:
        return None, 'Не знайдено достатньо збіжних деталей полотна у фінальному кадрі.'
    source = np.float32([a[m.queryIdx].pt for m in matches])
    dest = np.float32([b[m.trainIdx].pt for m in matches])
    matrix, inliers = cv2.findHomography(source, dest, cv2.RANSAC, 3.0)
    if matrix is None or inliers is None:
        return None, 'Не вдалося зіставити геометрію полотна з фото каталогу.'
    valid = inliers.ravel().astype(bool)
    w,h = ref.size
    span = np.ptp(source[valid], axis=0)
    if np.count_nonzero(valid) < 8 or valid.mean() < .32 or min(span / (w,h)) < .24:
        return None, 'Збіги охоплюють замалу частину полотна або мають низьку надійність.'
    vertices = np.float32([[[0,0],[w,0],[w,h],[0,h]]])
    projected = cv2.perspectiveTransform(vertices,matrix)[0]
    if not np.isfinite(projected).all() or not cv2.isContourConvex(projected):
        return None, 'Межі полотна суперечливі.'
    area = abs(cv2.contourArea(projected)) / (view.width * view.height)
    sides = np.linalg.norm(projected - np.roll(projected,1,axis=0),axis=1)
    left,top = projected.min(axis=0)
    right,bottom = projected.max(axis=0)
    if (not .07 <= area <= .85 or sides.max() > sides.min() * 4.5 or
            left < -view.width*.13 or right > view.width*1.13 or
            top < -view.height*.03 or bottom > view.height*1.03):
        return None, 'Оцінені краї полотна виходять за кадр або мають неправдоподібні пропорції.'
    return (float(left*frame.width/view.width), float(top*frame.height/view.height),
            float(right*frame.width/view.width), float(bottom*frame.height/view.height)), None


def center_cover(frame, reference):
    if reference is None:
        return frame, {'shift':0, 'status':'unchanged', 'reason':'Немає придатного фото полотна з каталогу.'}
    bounds, reason = artwork_box(frame, reference)
    if not bounds:
        return frame, {'shift':0, 'status':'unchanged', 'reason':reason}
    w,h = frame.size
    shift = round(h / 2 - (bounds[1] + bounds[3]) / 2)
    if not shift:
        return frame, {'shift':0, 'status':'already_centered', 'bounds':bounds, 'reason':None}
    edge = min(abs(shift), max(1,h//20))
    strip = frame.crop((0,0,w,edge) if shift>0 else (0,h-edge,w,h))
    fill = ImageOps.flip(strip).resize((w,abs(shift)),Image.Resampling.BILINEAR)
    fill = fill.filter(ImageFilter.GaussianBlur(max(3, w//55)))
    output = frame.copy()
    output.paste(frame, (0,shift))
    output.paste(fill, (0,0 if shift>0 else h+shift))
    return output, {'shift':shift, 'status':'centered', 'bounds':bounds, 'reason':None}


def extract_cover_frame(video, out_jpg):
    start,duration = last_scene_start(video)
    position = start + (duration-start)*.5
    subprocess.run(['ffmpeg','-v','error','-y','-ss',f'{position:.2f}','-i',video,'-frames:v','1',
                    '-vf','scale=1080:-2','-q:v','2',out_jpg],check=True)
    return {'last_scene_start':round(start,2), 'cover_time':round(position,2), 'duration':round(duration,2)}


def cover_frame(video, out_jpg, *, reference=None):
    timing = extract_cover_frame(video, out_jpg)
    with Image.open(out_jpg) as source:
        frame = source.convert('RGB')
    adjusted, info = center_cover(frame, reference)
    if info['status'] == 'centered':
        adjusted.save(out_jpg,quality=95,subsampling=0)
    if info['reason']:
        logger.warning('Обкладинка %s без зсуву. %s', Path(video).stem, info['reason'])
    return dict(info, **timing)
