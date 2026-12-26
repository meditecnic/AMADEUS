import sys, numpy as np
a, b = np.load(sys.argv[1]), np.load(sys.argv[2])
print("largest difference in any number", np.abs(a - b).max(), "| least cosine", (a * b).sum(1).min())
