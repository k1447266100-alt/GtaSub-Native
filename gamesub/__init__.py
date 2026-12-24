"""GameSub offline radio subtitles."""

# numpy/scipy 会按 CPU 核数给 BLAS 线程池预留缓冲：这台 32 核机器上光是 import
# 就私有提交近 1 GB（numpy 499 MB + scipy.signal 535 MB），常驻却只有 95 MB。
# 识别热路径是 STFT／lfilter／小矩阵，多线程 BLAS 帮不上忙（实测四路 tick
# 单线程 58.0 ms vs 默认 55.9 ms，差异在噪声内），但单线程能把这份预留压到 70 MB。
# 必须在任何数值库被 import 之前设置，所以放在包初始化里。
import os as _os
for _name in ('OPENBLAS_NUM_THREADS', 'OMP_NUM_THREADS', 'MKL_NUM_THREADS', 'NUMEXPR_NUM_THREADS'):
    _os.environ.setdefault(_name, '1')