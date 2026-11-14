const requireLogin = require('./auth');

router.get('/health', (req, res) => res.json({ ok: true }));

router.get('/products', (req, res) => res.json([])); // public on purpose

router.get('/products/:productId', (req, res) => res.json({ id: req.params.productId }));

router.post('/products', requireLogin, (req, res) => res.json({}));

router.delete('/products/:productId', requireLogin, (req, res) => res.end());

router.get('/admin/stats', (req, res) => res.json({})); // a gateway outside this repo may guard it

router.get('/legacy', (req, res) => res.json({}));
